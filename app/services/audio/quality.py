import array
import math
import wave
from dataclasses import dataclass
from typing import Tuple

import webrtcvad


@dataclass(frozen=True)
class AudioQualityMetrics:
    """Các chỉ số chất lượng âm thanh đo trên PCM 16kHz 16-bit mono."""
    duration_sec: float
    clipping_ratio: float
    noise_floor_db: float
    speech_peak_db: float
    snr_db: float
    silence_ratio: float
    voiced_frames: int
    total_frames: int
    speech_duration_sec: float
    need_denoise: bool
    need_vad: bool

    @property
    def is_fast_path(self) -> bool:
        return not self.need_denoise and not self.need_vad

    @property
    def path_name(self) -> str:
        if self.is_fast_path:
            return "fast_path"
        if self.need_denoise and self.need_vad:
            return "recovery_denoise_vad"
        if self.need_denoise:
            return "recovery_denoise"
        return "recovery_vad"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return -96.0
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


class AudioQualityAnalyzer:
    """
    Đánh giá nhanh chất lượng file WAV 16kHz 16-bit mono trong RAM (< 5ms):
    - SNR (dB) = p90(frame_dBFS) - p15(frame_dBFS)
    - Clipping ratio: tỉ lệ mẫu chạm ngưỡng +-32000
    - Silence ratio: tỉ lệ frame gần mức nền hoặc < -50 dBFS
    - Speech duration: số frame có tiếng nói theo WebRTC VAD (mode 1 nhẹ nhàng)
    """

    def __init__(
        self,
        snr_threshold_db: float = 18.0,
        silence_ratio_threshold: float = 0.45,
        clipping_threshold: float = 0.01,
        vad_mode: int = 1,
        frame_duration_ms: int = 30,
    ):
        self.snr_threshold_db = snr_threshold_db
        self.silence_ratio_threshold = silence_ratio_threshold
        self.clipping_threshold = clipping_threshold
        self.vad_mode = vad_mode
        self.frame_duration_ms = frame_duration_ms
        self._vad = webrtcvad.Vad(vad_mode)

    def analyze_wav(self, wav_path: str) -> AudioQualityMetrics:
        with wave.open(wav_path, "rb") as wf:
            sample_rate = wf.getframerate()
            num_channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            pcm_data = wf.readframes(wf.getnframes())

        if sample_rate != 16000 or num_channels != 1 or sample_width != 2:
            raise ValueError(f"AudioQualityAnalyzer yêu cầu WAV 16kHz 16-bit mono, nhận: {sample_rate}Hz/{num_channels}ch/{sample_width*8}bit")

        samples = array.array("h")
        samples.frombytes(pcm_data)
        total_samples = len(samples)
        if total_samples == 0:
            return AudioQualityMetrics(
                duration_sec=0.0,
                clipping_ratio=0.0,
                noise_floor_db=-96.0,
                speech_peak_db=-96.0,
                snr_db=0.0,
                silence_ratio=1.0,
                voiced_frames=0,
                total_frames=0,
                speech_duration_sec=0.0,
                need_denoise=False,
                need_vad=False,
            )

        duration_sec = total_samples / 16000.0
        clipped = sum(1 for s in samples if s >= 32000 or s <= -32000)
        clipping_ratio = clipped / total_samples

        frame_samples = int(16000 * (self.frame_duration_ms / 1000.0))  # 480 samples
        frame_bytes = frame_samples * 2  # 960 bytes
        total_frames = len(pcm_data) // frame_bytes

        frame_dbs: list[float] = []
        vad_flags: list[bool] = []
        voiced_frames = 0

        for idx in range(total_frames):
            s_start = idx * frame_samples
            s_end = s_start + frame_samples
            b_start = idx * frame_bytes
            b_end = b_start + frame_bytes

            # RMS dBFS
            sq_sum = 0
            for v in samples[s_start:s_end]:
                sq_sum += v * v
            rms = math.sqrt(sq_sum / frame_samples)
            db = 20.0 * math.log10(rms / 32768.0) if rms > 1.0 else -96.0
            frame_dbs.append(db)

            is_sp = self._vad.is_speech(pcm_data[b_start:b_end], 16000)
            vad_flags.append(is_sp)
            if is_sp:
                voiced_frames += 1

        speech_dbs = sorted(db for db, sp in zip(frame_dbs, vad_flags) if sp)
        non_speech_dbs = sorted(db for db, sp in zip(frame_dbs, vad_flags) if not sp)

        speech_peak_db = _percentile(speech_dbs or sorted(frame_dbs), 0.90)
        if len(non_speech_dbs) >= 2:
            noise_floor_db = _percentile(non_speech_dbs, 0.50)
        else:
            # Người dùng nói gần như liên tục suốt đoạn ghi âm (ít hơn 2 frame nền)
            noise_floor_db = min(frame_dbs) if frame_dbs else -96.0

        snr_db = max(0.0, speech_peak_db - noise_floor_db)

        # Khoảng lặng thực sự: frame không có speech hoặc năng lượng rất thấp (< -50 dBFS)
        silent_frames = sum(1 for db, sp in zip(frame_dbs, vad_flags) if (not sp) or db <= -50.0)
        silence_ratio = (silent_frames / total_frames) if total_frames > 0 else 1.0
        speech_duration_sec = voiced_frames * (self.frame_duration_ms / 1000.0)

        # Nếu gần như toàn bộ clip là giọng nói (< 2 frame nền) và tín hiệu đủ rõ -> không ép denoise vì thiếu mẫu nền
        has_enough_noise_sample = len(non_speech_dbs) >= 2
        need_denoise = (has_enough_noise_sample and snr_db < self.snr_threshold_db) or (
            clipping_ratio >= self.clipping_threshold
        )
        need_vad = silence_ratio >= self.silence_ratio_threshold

        return AudioQualityMetrics(
            duration_sec=round(duration_sec, 3),
            clipping_ratio=round(clipping_ratio, 5),
            noise_floor_db=round(noise_floor_db, 2),
            speech_peak_db=round(speech_peak_db, 2),
            snr_db=round(snr_db, 2),
            silence_ratio=round(silence_ratio, 3),
            voiced_frames=voiced_frames,
            total_frames=total_frames,
            speech_duration_sec=round(speech_duration_sec, 3),
            need_denoise=need_denoise,
            need_vad=need_vad,
        )
