import os
import time
import threading
import requests
from urllib3.exceptions import NewConnectionError
from typing import Dict, Any, Optional
from app.ai.models.base import ModelProvider

# Exact ~270-token system prompt aligned with fine-tune dataset (ai_benchmark_voice/finetune_data/train.jsonl)
COMPACT_SYSTEM_PROMPT = (
    "You are an AI for Vietnamese transaction logging. Parse input into JSON only.\n"
    "Intents (ONLY 8 allowed, never invent new intent): ban_hang, mua_hang, chi_phi, "
    "khach_ghi_no, thu_no_khach, ghi_no_nha_cung_cap, tra_no_nha_cung_cap, khac.\n"
    "Key rules:\n"
    '- "Khách chuyển khoản ..." or "Bàn số X thanh toán/tính tiền..." -> ban_hang.\n'
    '- "Chi/đóng/trả tiền điện, nước, gas, mặt bằng, lương, ship, sửa chữa..." -> chi_phi (NOT mua_hang).\n'
    '- "Ghi nợ [tên người / không rõ NCC] ... tiền hàng" -> khach_ghi_no (NOT ghi_no_nha_cung_cap).\n'
    '- "Nhà cung cấp/đại lý/mối sỉ/xưởng/lò mổ cho nợ (lô hàng/nguyên liệu)..." -> ghi_no_nha_cung_cap; '
    "trả tiền cho họ -> tra_no_nha_cung_cap.\n"
    '- "Hoàn tiền cho khách / đổi trả / hủy đơn" -> khac.\n'
    "- Always extract entities: product (tên hàng/món), quantity (number, incl. decimals like 0.5, 1.5), unit, "
    "customer (người mua/khách nợ/khách trả), supplier (NCC/lò mổ/vựa/đại lý/mối bán).\n"
    "- NEVER guess or invent price/total_price. If user does not state a price, set price=null and total_price=null.\n"
    "Output JSON schema:\n"
    '{"status":"success|error","intent":"string","type":"income|expense|none",'
    '"entities":{"product":"string|null","price":"number|null","total_price":"number|null",'
    '"quantity":"number|null","unit":"string|null","customer":"string|null","supplier":"string|null",'
    '"date":"string|null","payment":"string|null","category":"string|null"},"missing_fields":[]}'
)


_local = threading.local()


def _cannot_connect(error: Exception) -> bool:
    """Không mở được kết nối tới server (khác với kết nối cũ bị đóng giữa chừng)."""
    reason = getattr(error.args[0] if error.args else None, "reason", None)
    return isinstance(reason, NewConnectionError)


def _post(url: str, **kwargs) -> requests.Response:
    """
    POST dùng lại kết nối (mỗi luồng một Session) để không bắt tay TCP/TLS lại ở mỗi câu.
    Server đóng kết nối rảnh đúng lúc gửi thì thử lại một lần trên kết nối mới.
    """
    session = getattr(_local, "session", None)
    if session is None:
        session = _local.session = requests.Session()
    try:
        return session.post(url, **kwargs)
    except requests.exceptions.ConnectTimeout:
        raise
    except requests.exceptions.ConnectionError as error:
        if _cannot_connect(error):  # GPU tắt / đường hầm đứt: thử lại chỉ bắt người dùng chờ gấp đôi
            raise
        return session.post(url, **kwargs)


class VLLMModel(ModelProvider):
    """
    Mô hình LLM chạy trên GPU server (vLLM / FastAPI OpenAI-compatible API).
    Mặc định dùng COMPACT_SYSTEM_PROMPT (~220 tokens) khớp 100% với bản fine-tune 4B
    (đặt VLLM_USE_COMPACT_PROMPT=false trong .env nếu muốn gửi full prompt 3.4k tokens).
    """

    def __init__(
        self,
        model_name: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.0,
        timeout: Optional[float] = None,
    ):
        name = model_name or os.getenv("VLLM_MODEL") or "Qwen/Qwen3-4B"
        self.use_compact_prompt = os.getenv("VLLM_USE_COMPACT_PROMPT", "true").strip().lower() != "false"
        default_prompt = COMPACT_SYSTEM_PROMPT if self.use_compact_prompt else system_prompt
        super().__init__(model_name=name, system_prompt=default_prompt)
        raw_url = (base_url or os.getenv("VLLM_BASE_URL") or "http://127.0.0.1:8000/v1").strip()
        self.base_url = raw_url.rstrip("/")
        self.api_key = (api_key or os.getenv("VLLM_API_KEY") or "").strip()
        self.temperature = temperature
        # Đọc VLLM_TIMEOUT trong .env (trước đây bị bỏ qua, luôn chờ 60s). Có model dự phòng
        # (AI_FALLBACK_MODEL) thì nên để ngắn (vd 10s) để GPU treo không giữ người dùng quá lâu.
        if timeout is None:
            try:
                timeout = float(os.getenv("VLLM_TIMEOUT", "60"))
            except ValueError:
                timeout = 60.0
        self.timeout = timeout
        # Riêng bước mở kết nối chỉ chờ ngắn: GPU tắt thì chuyển sang model dự phòng ngay.
        try:
            self.connect_timeout = float(os.getenv("VLLM_CONNECT_TIMEOUT", "1"))
        except ValueError:
            self.connect_timeout = 1.0
        self.max_tokens = int(os.getenv("VLLM_MAX_TOKENS", "352"))

    def predict(
        self,
        text: str,
        business_type: str = "PRODUCER",
        knowledge: str = "",
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gọi OpenAI-compatible /chat/completions trên GPU server với JSON mode."""
        if self.use_compact_prompt:
            # Khớp chính xác format lúc train LoRA (USER INPUT:\n<norm_text>, prompt ~270 tokens)
            user_prompt = f"USER INPUT:\n{text.strip()}"
            active_system_prompt = COMPACT_SYSTEM_PROMPT
        else:
            user_prompt = f"USER INPUT:\n{text.strip()}"
            if knowledge and knowledge.strip():
                user_prompt += (
                    f"\n\nRELEVANT KNOWLEDGE:\n{knowledge.strip()}\n"
                    "(Áp dụng kiến thức trên để chuẩn hóa từ lóng, phương ngữ hoặc quy cách đóng gói nếu có trong câu nói)."
                )
            active_system_prompt = system_prompt if system_prompt is not None else self.system_prompt

        headers = {
            "Content-Type": "application/json",
            "ngrok-skip-browser-warning": "true",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model_name,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            # Câu nhiều món sinh tới ~290 token; mặc định của server (256) cắt mất đuôi JSON
            "max_tokens": self.max_tokens,
            # Qwen3.5 mặc định "suy nghĩ" trước khi trả lời (chậm, hỏng JSON); LoRA train với thinking tắt
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": active_system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        start_time = time.perf_counter()
        error_msg = None
        prediction = {"intent": "khac", "entities": {}}
        input_tokens = None
        output_tokens = None

        try:
            resp = _post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=(self.connect_timeout, self.timeout),
            )
            latency_ms = (time.perf_counter() - start_time) * 1000.0

            if resp.status_code == 200:
                data = resp.json()
                usage = data.get("usage") or {}
                input_tokens = usage.get("prompt_tokens")
                output_tokens = usage.get("completion_tokens")
                choices = data.get("choices") or []
                raw_content = choices[0].get("message", {}).get("content", "") if choices else ""
                prediction = self._sanitize_prediction(self.extract_json(raw_content))
            else:
                error_msg = f"vLLM HTTP {resp.status_code}: {resp.text[:300]}"
        except Exception as e:
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            error_msg = str(e)

        return {
            "prediction": prediction,
            "latency_ms": round(latency_ms, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "error": error_msg,
        }

    @staticmethod
    def _sanitize_prediction(pred: Any) -> Dict[str, Any]:
        """Chuẩn hóa nhẹ kiểu dữ liệu và vai trò customer/supplier từ output 4B."""
        if not isinstance(pred, dict):
            return {"status": "success", "intent": "khac", "type": "none", "entities": {}, "missing_fields": []}

        intent = str(pred.get("intent") or "khac").strip()
        raw_ents = pred.get("entities") if isinstance(pred.get("entities"), dict) else {}
        ents: Dict[str, Any] = {}
        for k in ("product", "price", "total_price", "quantity", "unit", "customer", "supplier", "date", "payment", "category"):
            v = raw_ents.get(k)
            if v in ("", "null", "None", "nan"):
                v = None
            elif k in ("price", "total_price", "quantity") and isinstance(v, str):
                try:
                    f = float(v.replace(",", ".").strip())
                    v = int(f) if f.is_integer() else f
                except ValueError:
                    pass
            elif isinstance(v, str):
                v = v.strip() or None
            ents[k] = v

        # Giữ nguyên các field phụ nếu có (vd items, amount_paid...)
        for k, v in raw_ents.items():
            if k not in ents:
                ents[k] = v

        # Đồng bộ vai trò customer <-> supplier nếu 4B gán nhầm cột theo intent
        if intent in ("mua_hang", "nhap_hang", "ghi_no_nha_cung_cap", "tra_no_nha_cung_cap"):
            if not ents.get("supplier") and ents.get("customer"):
                ents["supplier"] = ents["customer"]
                ents["customer"] = None
        elif intent in ("ban_hang", "khach_ghi_no", "thu_no_khach"):
            if not ents.get("customer") and ents.get("supplier"):
                ents["customer"] = ents["supplier"]
                ents["supplier"] = None

        return {**pred, "intent": intent, "entities": ents}
