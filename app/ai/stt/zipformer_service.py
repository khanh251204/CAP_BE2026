"""
Nhận giọng nói bằng Zipformer đã huấn luyện trên giọng bán hàng ba miền, chạy ngay trên CPU máy chủ.

Model (~160 MB) nằm ngoài git ở `settings.STT_ZIPFORMER_DIR`. Máy chưa có model hoặc model lỗi thì dùng Groq Whisper.
"""
import logging
import threading
import wave
from pathlib import Path

import numpy as np

from app.ai.stt.spoken_numbers import format_spoken_text
from app.ai.stt.zipformer_tail import TAIL_BLANK_PENALTY, decode_with_tail
from app.configs.settings import settings
from app.services.audio.hallucination import is_speech_hallucination

logger = logging.getLogger(__name__)

BE_ROOT = Path(__file__).resolve().parents[3]
PARTS = ("encoder", "decoder", "joiner")


class ZipformerService:
    def __init__(self, model_dir: str | None = None):
        self._dir = BE_ROOT / (model_dir or settings.STT_ZIPFORMER_DIR)
        self._lock = threading.Lock()
        self._model = None
        self._tail_model = None

    def _files(self) -> dict:
        return {part: next(iter(sorted(self._dir.glob(f"{part}*.onnx"))), None) for part in PARTS}

    @property
    def model_name(self) -> str:
        return self._dir.name

    def is_installed(self) -> bool:
        return (self._dir / "tokens.txt").exists() and all(self._files().values())

    def _load(self) -> None:
        if self._model is not None:
            return
        import sherpa_onnx

        common = dict(
            tokens=str(self._dir / "tokens.txt"),
            num_threads=settings.STT_THREADS,
            sample_rate=16000,
            feature_dim=80,
            provider="cpu",
            **{part: str(path) for part, path in self._files().items()},
        )
        create = sherpa_onnx.OfflineRecognizer.from_transducer
        self._tail_model = create(decoding_method="greedy_search", blank_penalty=TAIL_BLANK_PENALTY, **common)
        self._model = create(decoding_method="modified_beam_search", max_active_paths=8, **common)
        logger.info(f"[STT] Đã nạp Zipformer từ {self._dir.name}")

    def preload_in_background(self) -> None:
        """Nạp model lúc khởi động để câu nói đầu tiên không phải chờ."""
        if settings.STT_ENGINE != "groq" and self.is_installed():
            threading.Thread(target=self._preload, name="stt-preload", daemon=True).start()

    def _preload(self) -> None:
        try:
            with self._lock:
                self._load()
        except Exception as e:
            logger.warning(f"[STT] Không nạp sẵn được Zipformer: {e}")

    def transcribe(self, file_path: str) -> str:
        """`file_path`: WAV 16 kHz mono 16-bit do AudioPipeline tạo ra."""
        with wave.open(file_path, "rb") as wf:
            if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) != (16000, 1, 2):
                raise ValueError("Zipformer cần WAV 16 kHz mono 16-bit")
            audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        with self._lock:  # mỗi lúc một câu, tránh giành CPU
            self._load()
            raw = decode_with_tail(self._model, self._tail_model, audio)
        text = format_spoken_text(raw)
        return "" if is_speech_hallucination(text) else text


zipformer_service = ZipformerService()


class AutoSttService:
    """Zipformer trước; chưa cài hoặc lỗi thì Groq Whisper. Zipformer trả rỗng thì để rỗng: gửi tiếp cho Whisper
    với đoạn ghi quá nhỏ chỉ nhận về câu bịa."""

    def uses_zipformer(self) -> bool:
        return settings.STT_ENGINE != "groq" and zipformer_service.is_installed()

    def transcribe(self, file_path: str) -> str:
        return self.transcribe_with_engine(file_path)[0]

    def transcribe_with_engine(self, file_path: str) -> tuple[str, dict]:
        """(câu chữ, model đã thật sự nhận giọng nói) — Zipformer lỗi giữa chừng thì là Groq Whisper."""
        from app.ai.version import GROQ_STT, zipformer_stt
        from app.services.groq_service import groq_service

        if self.uses_zipformer():
            try:
                return zipformer_service.transcribe(file_path), zipformer_stt(zipformer_service.model_name)
            except Exception as e:
                logger.error(f"[STT] Zipformer lỗi, chuyển sang Groq Whisper: {e}", exc_info=True)
        return groq_service.transcribe(file_path), dict(GROQ_STT)


auto_stt_service = AutoSttService()
