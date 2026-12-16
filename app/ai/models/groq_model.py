import time
import os
from typing import Dict, Any, Optional
from app.ai.models.base import ModelProvider


class GroqModel(ModelProvider):
    """Mô hình inference gọi qua Groq API."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.0
    ):
        name = model_name or "qwen/qwen3.8-27b"
        super().__init__(model_name=name, system_prompt=system_prompt)

        from app.ai.llm.groq_client_pool import GroqFailoverClient, get_groq_pool

        # Truyền api_key -> chỉ dùng đúng key đó (benchmark/evaluation).
        # Mặc định dùng pool chung: GROQ_API_KEY lỗi thì tự chuyển sang GROQ_API_KEY_2.
        self.groq = GroqFailoverClient([api_key]) if api_key else get_groq_pool()
        self.temperature = temperature

    def predict(
        self,
        text: str,
        business_type: str = "PRODUCER",
        knowledge: str = "",
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gọi Groq Chat Completions API với response_format JSON."""
        user_prompt = f"USER INPUT:\n{text.strip()}"

        if knowledge and knowledge.strip():
            user_prompt += f"\n\nRELEVANT KNOWLEDGE:\n{knowledge.strip()}\n(Áp dụng kiến thức trên để chuẩn hóa từ lóng, phương ngữ hoặc quy cách đóng gói nếu có trong câu nói)."

        # Prompt rút gọn theo gói tính năng của tài khoản (do agent truyền vào) thì dùng nguyên văn;
        # không có thì cắt tỉa prompt mặc định theo câu nói (bỏ khối công nợ / chi phí không liên quan).
        active_system_prompt = system_prompt if system_prompt is not None else self.system_prompt_for(text)

        start_time = time.perf_counter()
        error_msg = None
        prediction = {"intent": "khac", "entities": {}}
        input_tokens = None
        output_tokens = None

        # Tắt chế độ thinking của Qwen để giảm độ trễ (trích xuất JSON không cần suy luận dài).
        # Đổi bằng GROQ_REASONING_EFFORT (vd "default" để bật lại); để trống = không gửi tham số.
        extra = {}
        # Giới hạn độ dài đầu ra: JSON intent/entity ngắn; chặn model nói dài làm chậm.
        # GROQ_MAX_TOKENS=0 để bỏ giới hạn (đơn nhiều món có thể cần nhiều token hơn).
        try:
            max_tokens = int(os.getenv("GROQ_MAX_TOKENS", "1024"))
        except ValueError:
            max_tokens = 1024
        if max_tokens > 0:
            extra["max_tokens"] = max_tokens
        if "qwen" in self.model_name.lower():
            effort = os.getenv("GROQ_REASONING_EFFORT", "none").strip()
            if effort:
                extra["reasoning_effort"] = effort

        try:
            response = self.groq.call(
                lambda client: client.chat.completions.create(
                    model=self.model_name,
                    temperature=self.temperature,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": active_system_prompt},
                        {"role": "user", "content": user_prompt}
                    ],
                    **extra
                )
            )

            latency_ms = (time.perf_counter() - start_time) * 1000.0

            if response.usage:
                input_tokens = response.usage.prompt_tokens
                output_tokens = response.usage.completion_tokens

            raw_content = response.choices[0].message.content or ""
            prediction = self.extract_json(raw_content)

        except Exception as e:
            latency_ms = (time.perf_counter() - start_time) * 1000.0
            error_msg = str(e)

        # Số key đã thử / thời gian chờ hạn mức của lần gọi này (để biết lần chậm vì đâu)
        transport = None
        try:
            from app.ai.llm.groq_client_pool import last_call_stats
            st = last_call_stats()
            if st and (st.get("key_attempts", 0) > 1 or st.get("rate_wait_ms") or st.get("errors")):
                transport = st
        except Exception:
            transport = None

        return {
            "prediction": prediction,
            "latency_ms": round(latency_ms, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "error": error_msg,
            "transport": transport,
        }
