import os
import tempfile
import logging
from typing import Optional

from app.services.audio.decoder import AudioDecoder, AudioProcessingError, AudioInvalidError, AudioTooShortError
from app.services.audio.noise_suppression import NoiseSuppressor, FFmpegNoiseSuppressor
from app.services.audio.vad import VoiceActivityDetector, NoSpeechError
from app.services.audio.speaker_verification import SpeakerVerifier, DummySpeakerVerifier, SpeakerNotVerifiedError

logger = logging.getLogger(__name__)


def _env_flag(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


class AudioPipeline:
    """
    Orchestration service độc lập cho xử lý âm thanh:
    1. Decode -> PCM 16 kHz mono 16-bit bằng MỘT lần gọi FFmpeg, xuất thẳng qua pipe (không ghi WAV trung gian)
    2. Khử ồn FFmpeg afftdn: TẮT mặc định (tốn thêm thời gian, WER gần như không đổi theo benchmark v1.2);
       bật bằng AUDIO_DENOISE=true, khi bật thì chạy chung trong cùng lần gọi FFmpeg ở bước 1
    3. WebRTC VAD lọc khoảng lặng ngay trong bộ nhớ
    4. Optional Speaker Verification (chỉ ghi file tạm khi tính năng đang bật)
    5. Trả về WAV bytes (process_to_wav_bytes) hoặc đường dẫn file WAV (process, giữ tương thích)

    Ràng buộc:
    - Không gọi Groq, không parse intent, không truy cập database.
    """

    def __init__(
        self,
        decoder: Optional[AudioDecoder] = None,
        noise_suppressor: Optional[NoiseSuppressor] = None,
        vad: Optional[VoiceActivityDetector] = None,
        speaker_verifier: Optional[SpeakerVerifier] = None,
        denoise: Optional[bool] = None,
    ):
        self.decoder = decoder or AudioDecoder()
        self.noise_suppressor = noise_suppressor or FFmpegNoiseSuppressor()
        self.vad = vad or VoiceActivityDetector()
        self.speaker_verifier = speaker_verifier or DummySpeakerVerifier()
        self.denoise = _env_flag("AUDIO_DENOISE", False) if denoise is None else denoise

    def _denoise_filter(self) -> Optional[str]:
        if not self.denoise:
            return None
        nf = getattr(self.noise_suppressor, "noise_floor_db", -25.0)
        return f"highpass=f=80,afftdn=nf={nf}:tn=1"

    def process_to_wav_bytes(self, input_path: str, user_id: Optional[int] = None) -> bytes:
        """Chạy toàn bộ tiền xử lý, trả về WAV (16 kHz mono) đã lọc khoảng lặng, nằm trong bộ nhớ."""
        logger.info(f"Bắt đầu Audio Pipeline cho file: {os.path.basename(input_path)}")

        pcm = self.decoder.decode_to_pcm(input_path, audio_filter=self._denoise_filter())
        speech_pcm = self.vad.process_pcm(pcm)
        wav_bytes = VoiceActivityDetector.pcm_to_wav_bytes(speech_pcm, self.vad.sample_rate)

        if getattr(self.speaker_verifier, "enabled", True):
            tmp = tempfile.NamedTemporaryFile(suffix="_sv.wav", delete=False)
            try:
                tmp.write(wav_bytes)
                tmp.close()
                if self.speaker_verifier.verify(tmp.name, user_id=user_id) is False:
                    logger.warning("Speaker verification failed: Giọng nói không khớp")
                    raise SpeakerNotVerifiedError("Không xác định được giọng nói người dùng.")
            finally:
                if os.path.exists(tmp.name):
                    os.remove(tmp.name)

        return wav_bytes

    def process(self, input_path: str, user_id: Optional[int] = None) -> str:
        """
        Giữ tương thích: chạy pipeline rồi ghi WAV ra file tạm, trả về đường dẫn.
        Người gọi chịu trách nhiệm xóa file.
        """
        wav_bytes = self.process_to_wav_bytes(input_path, user_id=user_id)
        tmp = tempfile.NamedTemporaryFile(suffix="_vad.wav", delete=False)
        tmp.write(wav_bytes)
        tmp.close()
        return tmp.name
