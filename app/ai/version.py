"""
AI Pipeline and Model Versioning Configuration for Capstone 1.
Cung cấp định danh phiên bản rõ ràng cho mô hình, prompt và pipeline xử lý AI.
"""
from typing import Dict, Any, Optional

AI_PIPELINE_VERSION = "1.0.0"

STT_PROVIDER = "Groq"
STT_MODEL = "whisper-large-v3-turbo"
STT_MODEL_VERSION = "2024-v3-turbo"

GROQ_STT = {"provider": STT_PROVIDER, "model": STT_MODEL, "version": STT_MODEL_VERSION}

LLM_PROVIDER = "Groq"
LLM_MODEL = "qwen/qwen3.8-27b"
LLM_MODEL_VERSION = "qwen3.8-27b"
PROMPT_VERSION = "1.7.2"  # 1.7.2: tiền chỗ bán, sạp chợ là chi phí; 1.7.1: ton_kho hỏi hàng còn trong kho; 1.7.0: nhiều giao dịch trong một câu (transactions); 1.6.0: tra_cuu thêm loai goi_y_nhap; 1.5.0: thêm khai_dinh_muc (17 intent); 1.4.0: 16 intent, tra_cuu gộp bao_cao + tim_san_pham + câu hỏi tồn kho


def zipformer_stt(model_name: str) -> Dict[str, str]:
    return {"provider": "Zipformer", "model": model_name, "version": model_name}


def current_stt() -> Dict[str, str]:
    """Model STT máy chủ đang ưu tiên dùng. Câu ghi âm thì bước STT ghi lại model đã chạy thật."""
    try:
        from app.ai.stt.zipformer_service import auto_stt_service, zipformer_service

        if auto_stt_service.uses_zipformer():
            return zipformer_stt(zipformer_service.model_name)
    except Exception:
        pass
    return dict(GROQ_STT)


def get_ai_metadata(llm_model: Optional[str] = None) -> Dict[str, Any]:
    """
    Trả về metadata phiên bản chuẩn hóa cho quá trình suy luận AI.
    llm_model: model thực tế đang chạy (ACTIVE_AI_MODEL có thể khác mặc định).
    """
    model = llm_model or LLM_MODEL
    model_version = LLM_MODEL_VERSION if model == LLM_MODEL else model.split("/")[-1]
    return {
        "pipeline_version": AI_PIPELINE_VERSION,
        "prompt_version": PROMPT_VERSION,
        "stt": current_stt(),
        "llm": {
            "provider": LLM_PROVIDER,
            "model": model,
            "version": model_version,
            "prompt_version": PROMPT_VERSION,
        }
    }
