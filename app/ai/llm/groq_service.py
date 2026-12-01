import os
import json
import inspect
import logging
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
        self.active_ai_model = (os.getenv("ACTIVE_AI_MODEL") or "qwen").strip()

        from app.ai.models import get_model_provider

        _GROQ_ALIASES = {
            "qwen_27b": "qwen/qwen3.8-27b",
            "groq_qwen_27b": "qwen/qwen3.8-27b",
            "qwen": "qwen/qwen3.8-27b",
            "groq_120b": "openai/gpt-oss-120b",
            "groq_20b": "openai/gpt-oss-20b",
        }

        key_lower = self.active_ai_model.lower()
        if key_lower in _GROQ_ALIASES:
            self.analysis_model = _GROQ_ALIASES[key_lower]
            self.provider = get_model_provider(provider_name="groq", model_name=self.analysis_model)

        elif key_lower == "qwen_local":
            # Qwen2.5 không có bản 2.5B; dùng 1.5B (khớp mặc định của LlamaLocalModel)
            self.analysis_model = "Qwen/Qwen2.5-1.5B-Instruct"
            self.provider = get_model_provider(provider_name="llama_local", model_name=self.analysis_model)

        elif key_lower.startswith("local:"):
            self.analysis_model = self.active_ai_model.split(":", 1)[1].strip()
            self.provider = get_model_provider(provider_name="llama_local", model_name=self.analysis_model)

        elif key_lower.startswith("vllm:") or key_lower == "vllm":
            model_part = self.active_ai_model.split(":", 1)[1].strip() if ":" in self.active_ai_model else (os.getenv("VLLM_MODEL") or "Qwen/Qwen3-4B")
            self.analysis_model = model_part
            self.provider = get_model_provider(provider_name="vllm", model_name=self.analysis_model)

        else:
            # Cho phép điền thẳng tên model Groq trong .env (vd: ACTIVE_AI_MODEL=qwen/qwen3.8-27b)
            self.analysis_model = self.active_ai_model
            self.provider = get_model_provider(provider_name="groq", model_name=self.analysis_model)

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

        try:
            # Sử dụng Model Provider từ app.ai.models
            # (Hàm predict sẽ tự động ghép system prompt và format JSON)
            # business_type không được dùng trong prompt: LLM chỉ trích xuất intent/entity,
            # quy tắc theo loại hình kinh doanh do backend áp dụng (AGENTS.md 2.1)
            predict_kwargs = {"text": text, "knowledge": knowledge}
            if system_prompt is not None and _accepts_system_prompt(self.provider.predict):
                predict_kwargs["system_prompt"] = system_prompt

            benchmark_result = self.provider.predict(**predict_kwargs)

            if benchmark_result.get("error"):
                raise ValueError(f"AI Provider Error: {benchmark_result['error']}")

            parsed = benchmark_result.get("prediction", {})

            # Gắn thêm metadata để tương thích với codebase cũ
            from app.ai.version import get_ai_metadata, PROMPT_VERSION, AI_PIPELINE_VERSION
            parsed.setdefault("provider", self.provider.__class__.__name__)
            parsed.setdefault("model", self.analysis_model)
            parsed.setdefault("prompt_version", PROMPT_VERSION)
            parsed.setdefault("pipeline_version", AI_PIPELINE_VERSION)
            parsed.setdefault("_ai_metadata", get_ai_metadata(self.analysis_model))

            # Số token input / output của lần gọi này (Data Lake ghi lại theo từng giao dịch)
            from app.ai.token_usage import build_usage
            parsed["token_usage"] = build_usage(
                self.analysis_model,
                benchmark_result.get("input_tokens"),
                benchmark_result.get("output_tokens"),
                benchmark_result.get("latency_ms"),
            )

            return parsed

        except Exception as error:
            from app.services.system_log_service import log_event
            log_event(
                level="ERROR",
                step="LLM",
                message=f"Lỗi khi chạy Pluggable AI Model: {str(error)}",
                detail={"model": self.analysis_model, "text": text, "error": str(error)},
                api_path="/ai/analyze"
            )
            raise error
