import os
import json
import time
import inspect
import logging
import threading
from functools import lru_cache

from dotenv import load_dotenv
from app.ai.llm.groq_client_pool import get_groq_pool
from app.configs.settings import settings

load_dotenv()
logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _accepts_system_prompt(predict_fn) -> bool:
    try:
        return "system_prompt" in inspect.signature(predict_fn).parameters
    except (TypeError, ValueError):
        return False


_GROQ_ALIASES = {
    "qwen_27b": "qwen/qwen3.8-27b",
    "groq_qwen_27b": "qwen/qwen3.8-27b",
    "qwen": "qwen/qwen3.8-27b",
    "groq_120b": "openai/gpt-oss-120b",
    "groq_20b": "openai/gpt-oss-20b",
}


def _build_provider(model_key: str):
    """Từ giá trị cấu hình (ACTIVE_AI_MODEL / AI_FALLBACK_MODEL) -> (tên model, provider)."""
    from app.ai.models import get_model_provider

    key = (model_key or "").strip()
    key_lower = key.lower()
    if key_lower in _GROQ_ALIASES:
        name = _GROQ_ALIASES[key_lower]
        return name, get_model_provider(provider_name="groq", model_name=name)

    if key_lower == "qwen_local":
        # Qwen2.5 không có bản 2.5B; dùng 1.5B (khớp mặc định của LlamaLocalModel)
        name = "Qwen/Qwen2.5-1.5B-Instruct"
        return name, get_model_provider(provider_name="llama_local", model_name=name)

    if key_lower.startswith("local:"):
        name = key.split(":", 1)[1].strip()
        return name, get_model_provider(provider_name="llama_local", model_name=name)

    if key_lower.startswith("vllm:") or key_lower == "vllm":
        name = key.split(":", 1)[1].strip() if ":" in key else (os.getenv("VLLM_MODEL") or "Qwen/Qwen3-4B")
        return name, get_model_provider(provider_name="vllm", model_name=name)

    # Cho phép điền thẳng tên model Groq trong .env (vd: ACTIVE_AI_MODEL=qwen/qwen3.8-27b)
    return key, get_model_provider(provider_name="groq", model_name=key)


MAX_FALLBACK_COOLDOWN_SECONDS = 600.0


class GroqService:
    """
    Service xử lý:
    1. Speech-to-Text bằng Groq Whisper
    2. Phân tích transaction bằng AI Benchmark Model Provider (Pluggable)
    """

    def __init__(self):
        self.groq = get_groq_pool()

        # ========================================================
        # PLUGGABLE AI MODEL INITIALIZATION
        # ========================================================
        # Đọc cấu hình từ .env (ACTIVE_AI_MODEL), mặc định là qwen (qwen/qwen3.8-27b).
        # Đổi sang GPT-OSS 120B: ACTIVE_AI_MODEL=groq_120b (hoặc điền thẳng tên model Groq).
        # Model chính lỗi (vd GPU thuê bị tắt / đường hầm đứt) thì tự gọi AI_FALLBACK_MODEL cho câu đó,
        # rồi tạm bỏ qua model chính AI_FALLBACK_COOLDOWN_SECONDS giây (mặc định 120) trước khi thử lại.
        # Lỗi liên tiếp thì thời gian bỏ qua tăng gấp đôi mỗi lần, tối đa MAX_FALLBACK_COOLDOWN_SECONDS.
        # Quản trị đổi model chính / dự phòng bằng .env rồi khởi động lại BE.
        self.active_ai_model = (os.getenv("ACTIVE_AI_MODEL") or "qwen").strip()
        self.analysis_model, self.provider = _build_provider(self.active_ai_model)

        self.fallback_ai_model = (os.getenv("AI_FALLBACK_MODEL") or "").strip()
        self.fallback_model = None
        self.fallback_provider = None
        if self.fallback_ai_model and self.fallback_ai_model.lower() != self.active_ai_model.lower():
            self.fallback_model, self.fallback_provider = _build_provider(self.fallback_ai_model)
        try:
            self.fallback_cooldown = float(os.getenv("AI_FALLBACK_COOLDOWN_SECONDS", "120"))
        except ValueError:
            self.fallback_cooldown = 120.0
        self._primary_down_until = 0.0
        self._primary_fail_streak = 0
        self._state_lock = threading.Lock()

    # ============================================================
    # SPEECH TO TEXT
    # ============================================================

    def transcribe(self, file_path: str) -> str:
        """
        Chuyển file âm thanh thành văn bản bằng Local STT (Zipformer).
        Đã bỏ Groq Whisper API fallback.
        """
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Không tìm thấy file: {file_path}")

        from app.services.local_whisper_service import local_whisper_service

        if not local_whisper_service.is_available():
            raise RuntimeError("Local STT (Zipformer) không khả dụng hoặc chưa bật LOCAL_STT_ENABLED.")

        return local_whisper_service.transcribe(file_path)

    # ============================================================
    # ANALYZE TRANSACTION
    # ============================================================

    def analyze_transaction(
        self,
        text: str,
        knowledge: str = "",
        system_prompt: str | None = None,
    ) -> dict:
        """
        Phân tích câu giao dịch bằng LLM thông qua Model Provider (Pluggable).
        Hỗ trợ truyền `system_prompt` rút gọn theo gói tính năng của tài khoản để giảm token và latency.
        """
        if not text or not text.strip():
            raise ValueError("Text giao dịch không được để trống.")

        from app.services.system_log_service import log_event

        primary = (self.analysis_model, self.provider)
        fallback = (self.fallback_model, self.fallback_provider) if self.fallback_provider is not None else None

        # Model chính vừa lỗi và còn trong thời gian tạm nghỉ -> đi thẳng sang dự phòng, không chờ GPU.
        if fallback is not None and time.monotonic() < self._primary_down_until:
            candidates = [fallback]
        else:
            candidates = [primary] + ([fallback] if fallback is not None else [])

        last_error = None
        for model_name, provider in candidates:
            is_primary = provider is self.provider
            try:
                parsed = self._predict_once(model_name, provider, text, knowledge, system_prompt)
                if not is_primary:
                    parsed["ai_fallback"] = {"from": self.analysis_model, "to": model_name}
                elif self._primary_down_until:
                    with self._state_lock:
                        self._primary_down_until = 0.0
                        self._primary_fail_streak = 0
                    logger.info("[AI] Model chính %s đã hoạt động lại", model_name)
                return parsed
            except Exception as error:
                last_error = error
                if is_primary and fallback is not None:
                    cooldown = self._pause_primary()
                    logger.warning(
                        "[AI] Model chính %s lỗi (%s) -> dùng dự phòng %s, tạm bỏ qua model chính %.0fs",
                        model_name, error, self.fallback_model, cooldown,
                    )
                    log_event(
                        level="WARNING",
                        step="LLM",
                        message=f"Model chính {model_name} lỗi, chuyển sang dự phòng {self.fallback_model}",
                        detail={"model": model_name, "fallback": self.fallback_model, "text": text, "error": str(error)},
                        api_path="/ai/analyze",
                    )
                    continue
                log_event(
                    level="ERROR",
                    step="LLM",
                    message=f"Lỗi khi chạy Pluggable AI Model: {str(error)}",
                    detail={"model": model_name, "text": text, "error": str(error)},
                    api_path="/ai/analyze",
                )
                raise
        raise last_error

    def _pause_primary(self) -> float:
        """Tạm bỏ qua model chính, trả về số giây. Nhiều câu lỗi cùng lúc chỉ tính một lần."""
        with self._state_lock:
            now = time.monotonic()
            if now >= self._primary_down_until:
                longest = max(self.fallback_cooldown, MAX_FALLBACK_COOLDOWN_SECONDS)
                seconds = min(self.fallback_cooldown * 2 ** min(self._primary_fail_streak, 10), longest)
                self._primary_fail_streak += 1
                self._primary_down_until = now + seconds
            return self._primary_down_until - now

    def _predict_once(self, model_name: str, provider, text: str, knowledge: str, system_prompt: str | None) -> dict:
        """Gọi 1 model, gắn metadata + token. Lỗi thì raise để analyze_transaction chuyển dự phòng."""
        # business_type không được dùng trong prompt: LLM chỉ trích xuất intent/entity,
        # quy tắc theo loại hình kinh doanh do backend áp dụng (AGENTS.md 2.1).
        # Mỗi provider tự chọn prompt của nó: vLLM fine-tune dùng prompt ngắn khớp lúc train,
        # Groq dùng prompt đầy đủ / cắt tỉa theo câu / rút gọn theo gói tài khoản (system_prompt).
        predict_kwargs = {"text": text, "knowledge": knowledge}
        if system_prompt is not None and _accepts_system_prompt(provider.predict):
            predict_kwargs["system_prompt"] = system_prompt

        benchmark_result = provider.predict(**predict_kwargs)

        if benchmark_result.get("error"):
            raise ValueError(f"AI Provider Error: {benchmark_result['error']}")

        parsed = benchmark_result.get("prediction", {})

        # Gắn thêm metadata để tương thích với codebase cũ
        from app.ai.version import get_ai_metadata, PROMPT_VERSION, AI_PIPELINE_VERSION
        parsed.setdefault("provider", provider.__class__.__name__)
        parsed.setdefault("model", model_name)
        parsed.setdefault("prompt_version", PROMPT_VERSION)
        parsed.setdefault("pipeline_version", AI_PIPELINE_VERSION)
        parsed.setdefault("_ai_metadata", get_ai_metadata(model_name))

        # Số token input / output của lần gọi này (Data Lake ghi lại theo từng giao dịch)
        from app.ai.token_usage import build_usage
        parsed["token_usage"] = build_usage(
            model_name,
            benchmark_result.get("input_tokens"),
            benchmark_result.get("output_tokens"),
            benchmark_result.get("latency_ms"),
            benchmark_result.get("transport"),
        )

        return parsed
