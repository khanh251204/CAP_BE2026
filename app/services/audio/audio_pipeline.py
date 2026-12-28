import os
import tempfile
import logging
from typing import Optional, List

from app.services.audio.decoder import AudioDecoder, AudioProcessingError, AudioInvalidError, AudioTooShortError
from app.services.audio.noise_suppression import NoiseSuppressor, FFmpegNoiseSuppressor
from app.services.audio.quality import AudioQualityAnalyzer, AudioQualityMetrics
from app.services.audio.vad import VoiceActivityDetector, NoSpeechError
from app.services.audio.speaker_verification import SpeakerVerifier, DummySpeakerVerifier, SpeakerNotVerifiedError

logger = logging.getLogger(__name__)


class AudioPipeline:
    """
    Orchestration service thích ứng (Adaptive) cho xử lý âm thanh:
    1. Decode/Convert -> WAV 16kHz Mono PCM 16-bit (skip FFmpeg nếu input đã chuẩn).
    2. Audio Quality Analysis (SNR, clipping, silence ratio, speech duration) trong RAM (< 5ms).
    3. Adaptive Routing:
       - Fast Path (âm thanh sạch, ít khoảng lặng): Bỏ qua Denoise & VAD rewrite, gửi thẳng decoded WAV.
       - Recovery Path (nhiễu hoặc khoảng lặng dài):
         * SNR thấp / clipping -> Denoise nhẹ nhàng (tránh mất âm tiết tiếng Việt / giọng địa phương).
         * Khoảng lặng dài -> WebRTC VAD (mode 1 + padding 300ms) cắt bớt khoảng lặng.
    4. Optional Speaker Verification (truyền user_id).
    5. Dọn dẹp toàn bộ file trung gian.
    """

    def __init__(
        self,
        decoder: Optional[AudioDecoder] = None,
        noise_suppressor: Optional[NoiseSuppressor] = None,
        vad: Optional[VoiceActivityDetector] = None,
        speaker_verifier: Optional[SpeakerVerifier] = None,
        quality_analyzer: Optional[AudioQualityAnalyzer] = None,
        adaptive: bool = False,
    ):
        self.decoder = decoder or AudioDecoder()
        self.noise_suppressor = noise_suppressor or FFmpegNoiseSuppressor()
        self.vad = vad or VoiceActivityDetector()
        self.speaker_verifier = speaker_verifier or DummySpeakerVerifier()
        self.quality_analyzer = quality_analyzer or AudioQualityAnalyzer()
        self.adaptive = adaptive
        self.last_metrics: Optional[AudioQualityMetrics] = None

    def process(self, input_path: str, user_id: Optional[int] = None) -> str:
        """
        Thực hiện pipeline tiền xử lý audio.
        - Mặc định (adaptive=False): Decode -> WebRTC VAD chỉ để phát hiện im lặng -> Optional SV.
          Trả về nguyên bản ghi: cắt khoảng lặng làm Zipformer nghe sai ("ba cân" -> "bà cần").
        - Nếu adaptive=True: Decode -> Quality Analysis -> Fast Path / Recovery Path -> Optional SV.
        Người gọi chịu trách nhiệm xóa file cuối cùng sau khi sử dụng.
        """
        intermediate_files: List[str] = []
        final_processed_path: Optional[str] = None
        self.last_metrics = None

        try:
            logger.info(f"Bắt đầu Audio Pipeline cho file: {os.path.basename(input_path)} (adaptive={self.adaptive})")

            # Bước 1: Decode & Normalize format -> WAV 16kHz Mono PCM 16-bit
            tmp_decoded = tempfile.NamedTemporaryFile(suffix="_decoded.wav", delete=False)
            tmp_decoded.close()
            decoded_path = tmp_decoded.name

            self.decoder.decode_and_normalize(input_path, decoded_path)

            if not self.adaptive:
                # Chế độ mặc định: bỏ quality analyzer & FFmpeg denoise
                current_path = decoded_path
                tmp_vad = tempfile.NamedTemporaryFile(suffix="_vad.wav", delete=False)
                tmp_vad.close()
                vad_path = tmp_vad.name
                intermediate_files.append(vad_path)
                try:
                    self.vad.process(decoded_path, vad_path)  # ném NoSpeechError / AudioTooShortError
                except Exception:
                    intermediate_files.append(decoded_path)
                    raise
            else:
                # Bước 2: Đánh giá chất lượng âm thanh (SNR, clipping, silence, speech duration)
                metrics = self.quality_analyzer.analyze_wav(decoded_path)
                self.last_metrics = metrics
                logger.info(
                    f"Audio quality: path={metrics.path_name}, snr={metrics.snr_db}dB, "
                    f"silence={metrics.silence_ratio:.2f}, speech={metrics.speech_duration_sec}s, "
                    f"clip={metrics.clipping_ratio:.4f}"
                )

                # Kiểm tra tiếng nói trước khi đi tiếp (tránh gọi Denoise / Whisper cho file im lặng)
                if metrics.voiced_frames == 0 or metrics.speech_peak_db < -55.0:
                    intermediate_files.append(decoded_path)
                    raise NoSpeechError("Không phát hiện giọng nói.")
                if metrics.voiced_frames < self.vad.min_speech_frames:
                    intermediate_files.append(decoded_path)
                    raise AudioTooShortError("Đoạn ghi âm quá ngắn.")

                # Bước 3: Adaptive Routing
                if metrics.is_fast_path:
                    # Fast Path: giữ nguyên decoded_path để tránh FFmpeg lần 2 và ghi file VAD dư thừa
                    current_path = decoded_path
                else:
                    intermediate_files.append(decoded_path)
                    current_path = decoded_path

                    if metrics.need_denoise:
                        tmp_denoised = tempfile.NamedTemporaryFile(suffix="_denoised.wav", delete=False)
                        tmp_denoised.close()
                        denoised_path = tmp_denoised.name

                        # Nhiễu vừa (12-18dB): tn=0 nhẹ nhàng để giữ âm tiết/giọng địa phương.
                        # Nhiễu nặng (< 12dB): bật tn=1 với ngưỡng -25dB.
                        if isinstance(self.noise_suppressor, FFmpegNoiseSuppressor):
                            severe_noise = metrics.snr_db < 12.0
                            self.noise_suppressor.process(
                                current_path,
                                denoised_path,
                                noise_floor_db=-25.0 if severe_noise else -30.0,
                                track_noise=severe_noise,
                            )
                        else:
                            self.noise_suppressor.process(current_path, denoised_path)

                        if metrics.need_vad:
                            intermediate_files.append(denoised_path)
                        current_path = denoised_path

                    if metrics.need_vad:
                        tmp_vad = tempfile.NamedTemporaryFile(suffix="_vad.wav", delete=False)
                        tmp_vad.close()
                        vad_path = tmp_vad.name
                        self.vad.process(current_path, vad_path)
                        current_path = vad_path

            # Bước 4: Optional Speaker Verification
            if self.speaker_verifier.verify(current_path, user_id=user_id) is False:
                logger.warning("Speaker verification failed: Giọng nói không khớp")
                intermediate_files.append(current_path)
                raise SpeakerNotVerifiedError("Không xác định được giọng nói người dùng.")

            final_processed_path = current_path
            return final_processed_path

        except Exception:
            if final_processed_path and os.path.exists(final_processed_path):
                try:
                    os.remove(final_processed_path)
                except Exception as ex_del:
                    logger.warning(f"Lỗi khi xóa file tạm {final_processed_path}: {ex_del}")
            raise

        finally:
            for f in intermediate_files:
                if f != final_processed_path and os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception as ex:
                        logger.warning(f"Lỗi khi dọn dẹp file tạm {f}: {ex}")
