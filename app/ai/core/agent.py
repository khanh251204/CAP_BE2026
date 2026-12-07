import asyncio
import importlib
import logging
import re
import time
from typing import Any, Optional

from app.ai.core.router import IntentRouter, OUT_OF_SCOPE_INTENTS, normalize_intent
from app.ai.intents.missing_info import (
    drop_unspoken_quantity,
    fill_missing_amount,
    missing_message,
    restore_negative_numbers,
)
from app.services.session_store_service import SessionStoreService
from app.services.sales_policy import (
    resolve_amount_paid,
    resolve_credit_sale_intent,
    resolve_payment,
    resolve_total_price,
)

logger = logging.getLogger(__name__)

UNKNOWN_INTENT_CODE = "UNKNOWN_INTENT"

UNKNOWN_INTENT_MESSAGE = (
    "Mình chưa xác định được nghiệp vụ bạn muốn ghi. "
    "Hiện trợ lý giọng nói hỗ trợ 7 nghiệp vụ: bán hàng, mua/nhập hàng, chi phí, "
    "ghi nợ khách, thu nợ khách, ghi nợ nhà cung cấp và trả nợ nhà cung cấp. "
    "Ví dụ: \"bán 5 lon coca\", \"nhập 10 thùng bia giá 200k\", \"khách An trả nợ 500k\", \"chi tiền điện 500k\"."
)

OUT_OF_SCOPE_INTENT_MESSAGE = (
    "Thao tác này hiện chưa hỗ trợ qua giọng nói ở phiên bản v1 (vui lòng thực hiện trực tiếp trên màn hình ứng dụng). "
    "Trợ lý giọng nói hiện hỗ trợ 7 nghiệp vụ: bán hàng, mua/nhập hàng, chi phí, "
    "ghi nợ khách, thu nợ khách, ghi nợ nhà cung cấp và trả nợ nhà cung cấp."
)

CONFIRM_WORDS = {
    "có",
    "ok",
    "okay",
    "đồng ý",
    "được",
    "ừ",
    "uh",
    "yes",
}

# Các câu chào hỏi / thử mic / cảm thán ngắn không phải câu lệnh giao dịch
_CHITCHAT_PATTERNS = re.compile(
    r"^(?:"
    r"a\s*lô(?:\s+a\s*lô)?(?:\s*1\s*2\s*3(?:\s*4)?)?|"
    r"alo(?:\s+alo)?(?:\s*1\s*2\s*3(?:\s*4)?)?|"
    r"xin\s+chào|chào\s+(?:bạn|em|anh|chị|ad|shop)|hello|hi|hey|"
    r"test(?:\s+mic|\s+âm\s+thanh)?|kiểm\s+tra\s+mic|nghe\s+rõ\s+không|"
    r"cảm\s+ơn(?:\s+nhiều|\s+nhé|\s+bạn)?|thank(?:s|\s+you)?|tạm\s+biệt|bye"
    r")$",
    re.IGNORECASE,
)

# Từ khóa nhận diện câu yêu cầu tính năng ngoài 7 intent (báo cáo, chốt sổ, quản lý danh mục SP, kiểm kho)
_OUT_OF_SCOPE_TEXT_PATTERN = re.compile(
    r"(?:\b(?:chốt\s+sổ|mở\s+lại\s+sổ|xem\s+báo\s+cáo|báo\s+cáo\s+doanh\s+thu|thống\s+kê\s+lãi\s+lỗ|"
    r"kiểm\s+kho|kiểm\s+kê\s+kho|xóa\s+sản\s+phẩm|xoá\s+sản\s+phẩm|sửa\s+tên\s+sản\s+phẩm|"
    r"đổi\s+tên\s+sản\s+phẩm|báo\s+hàng\s+hỏng)\b)",
    re.IGNORECASE,
)

# Từ khóa cho thấy câu nói thật sự mang ý định giao dịch / tiền bạc / dịch vụ (dùng để chống LLM đoán mò intent khi 0 entity)
_TRANSACTION_HINT_PATTERN = re.compile(
    r"(?:\b(?:"
    r"bán|mua|nhập|lấy|xuất|giao|đặt|"
    r"chi|trả|đóng|nộp|thanh\s+toán|thu|gửi|ứng|cọc|"
    r"nợ|chịu|thiếu|ghi\s+sổ|tất\s+toán|"
    r"tiền|phí|lương|thuê|giá|hóa\s+đơn|hoá\s+đơn|đơn|"
    r"cắt|sửa|rửa|giặt|ủi|nhuộm|gội|vá|thay|lắp"
    r")\b|\d)",
    re.IGNORECASE,
)


def _clean_utterance(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    # Giữ lại chữ cái (Unicode tiếng Việt), chữ số và khoảng trắng để kiểm tra nội dung thực
    stripped = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", stripped).strip()


def is_non_transactional_utterance(text: Any) -> bool:
    """Kiểm tra câu rỗng, chỉ có ký tự đặc biệt/dấu câu, hoặc câu thử mic/chào hỏi thuần túy."""
    cleaned = _clean_utterance(text)
    if not cleaned:
        return True
    if _CHITCHAT_PATTERNS.match(cleaned):
        return True
    return False


def _has_meaningful_entity(entities: Any) -> bool:
    """Kiểm tra xem LLM có bóc tách được ít nhất 1 thực thể nghiệp vụ có nghĩa hay không."""
    if not isinstance(entities, dict) or not entities:
        return False
    core_keys = (
        "product", "product_name", "quantity", "price", "total_price",
        "amount", "unit_price", "original_amount", "amount_paid",
        "customer", "customer_name", "supplier", "supplier_name",
        "category", "category_name",
    )
    for k in core_keys:
        val = entities.get(k)
        if val is not None and (not isinstance(val, str) or val.strip()):
            return True
    items = entities.get("items")
    if isinstance(items, list) and any(isinstance(it, dict) and any(v is not None and str(v).strip() for v in it.values()) for it in items):
        return True
    return False


def _build_unknown_intent_response(
    user_id: int,
    text: str,
    raw_intent: Any = None,
    analysis: Optional[dict] = None,
) -> dict:
    raw_str = str(raw_intent or "").strip().lower()
    is_out_of_scope = (
        raw_str in OUT_OF_SCOPE_INTENTS
        or bool(text and _OUT_OF_SCOPE_TEXT_PATTERN.search(text))
    )
    msg = OUT_OF_SCOPE_INTENT_MESSAGE if is_out_of_scope else UNKNOWN_INTENT_MESSAGE
    merged_analysis = dict(analysis) if isinstance(analysis, dict) else {"entities": {}}
    if raw_str and raw_str != "khac":
        merged_analysis["llm_intent"] = raw_intent
    merged_analysis["intent"] = "khac"
    merged_analysis["status"] = "unknown_intent"

    return {
        "success": False,
        "status": "unknown_intent",
        "code": UNKNOWN_INTENT_CODE,
        "user_id": user_id,
        "intent": "khac",
        "analysis": merged_analysis,
        "message": msg,
    }


class Agent:
    """
    AI Agent Orchestrator (Capstone 1 - 7 Core Intents).
    Chịu trách nhiệm orchestration:
    Input -> Pre-check -> Normalization -> LLM Analysis -> Unknown Intent Guard -> Router -> Handler.
    Tuyệt đối không chứa business logic cụ thể của từng intent.
    """

    def __init__(
        self,
        llm: Any,
        rag: Any = None,
        router: Any = None
    ):
        self.llm = llm
        self.rag = rag
        self.router = router or IntentRouter()

    def _missing_info(self, intent: str, entities: dict, analysis: dict) -> Optional[tuple[list, str]]:
        """
        LLM báo thiếu thông tin → kiểm tra lại bằng validator của intent (backend quyết định).
        """
        llm_missing = analysis.get("missing_fields") or []
        handler = self.router.get_handler(intent)
        try:
            module = importlib.import_module(type(handler).__module__.rsplit(".", 1)[0] + ".validator")
            val = module.validate(resolve_total_price(intent, entities))
        except Exception:
            return llm_missing, missing_message(llm_missing)
        if isinstance(val, dict) and not val.get("success"):
            missing = val.get("missing_fields") or llm_missing
            return missing, val.get("message") or missing_message(missing)
        return None

    async def run(
        self,
        user_id: int,
        text: str
    ) -> dict:
        raw_text = (text or "").strip() if isinstance(text, str) else ""

        # 1. Kiểm tra xác nhận nếu có pending confirmation
        normalized_lower = raw_text.lower()
        if normalized_lower in CONFIRM_WORDS:
            pending = SessionStoreService.get_confirmation(user_id)
            if pending:
                return {
                    "success": True,
                    "user_id": user_id,
                    "intent": pending["intent"],
                    "status": "confirmed",
                    "payload": pending["payload"]
                }
            # Nói "ok" / "đồng ý" khi KHÔNG có đơn chờ xác nhận -> báo không xác định được intent
            return _build_unknown_intent_response(user_id=user_id, text=raw_text)

        # 1b. Chặn sớm câu rỗng, chỉ có dấu câu, hoặc câu chào hỏi / thử mic (không tốn lượt gọi LLM)
        if is_non_transactional_utterance(raw_text):
            return _build_unknown_intent_response(user_id=user_id, text=raw_text)

        # 2. Normalization RAG
        t_start = time.perf_counter()
        knowledge = ""
        input_to_model = raw_text

        if self.rag:
            try:
                normalized_text, _ = await asyncio.to_thread(
                    self.rag.normalize,
                    raw_text
                )
                input_to_model = normalized_text
            except AttributeError:
                pass

        t_norm = time.perf_counter()

        # 3. LLM Analysis
        analysis = await asyncio.to_thread(
            self.llm.analyze_transaction,
            input_to_model,
            knowledge
        )
        t_llm = time.perf_counter()

        result = await self._handle_analysis(
            user_id=user_id,
            raw_text=raw_text,
            input_to_model=input_to_model,
            analysis=analysis,
            structured=False,
        )
        t_end = time.perf_counter()
        # Tách độ trễ từng khâu để biết khâu nào làm request AI vượt ngưỡng
        logger.info(
            "[AI latency] norm=%.0fms llm=%.0fms handler=%.0fms total=%.0fms",
            (t_norm - t_start) * 1000, (t_llm - t_norm) * 1000,
            (t_end - t_llm) * 1000, (t_end - t_start) * 1000,
        )
        return result

    async def run_structured(
        self,
        user_id: int,
        intent: str,
        entities: dict,
        text: str = "",
    ) -> dict:
        """
        Nhập nhanh có cấu trúc từ biểu mẫu (/agent/form-drafts):
        - Bỏ qua hoàn toàn LLM inference.
        - Đi qua cùng chốt chặn 7 intent v1, chuẩn hóa giá/thanh toán, Intent Handler (Service + MCP)
          và SessionStoreService waiting_confirmation như giao dịch giọng nói.
        """
        raw_text = (text or "").strip() if isinstance(text, str) else ""
        norm_intent = normalize_intent(intent)
        if norm_intent == "khac" or not self.router.get_handler(norm_intent):
            return _build_unknown_intent_response(
                user_id=user_id,
                text=raw_text,
                raw_intent=intent,
                analysis={"intent": intent, "entities": dict(entities or {})},
            )

        from app.ai.core.form_draft import FormReferenceNotFoundError, resolve_form_references
        try:
            resolved_entities = await asyncio.to_thread(resolve_form_references, user_id, dict(entities or {}))
        except FormReferenceNotFoundError as ref_err:
            return {
                "success": True,
                "user_id": user_id,
                "intent": norm_intent,
                "analysis": {
                    "intent": norm_intent,
                    "entities": dict(entities or {}),
                    "status": "error",
                    "original_text": raw_text,
                    "input_source": "FORM",
                },
                "mcp_result": {
                    "success": False,
                    "status": ref_err.status,
                    "intent": norm_intent,
                    "message": ref_err.message,
                },
            }

        analysis = {
            "intent": norm_intent,
            "entities": resolved_entities,
            "status": "success",
            "original_text": raw_text,
            "input_source": "FORM",
        }
        return await self._handle_analysis(
            user_id=user_id,
            raw_text=raw_text,
            input_to_model=raw_text,
            analysis=analysis,
            structured=True,
        )

    async def _handle_analysis(
        self,
        user_id: int,
        raw_text: str,
        input_to_model: str,
        analysis: Any,
        structured: bool = False,
    ) -> dict:
        # 4. Kiểm tra format kết quả phân tích
        if not isinstance(analysis, dict):
            return {
                "success": False,
                "status": "unknown_intent",
                "code": UNKNOWN_INTENT_CODE,
                "user_id": user_id,
                "intent": "khac",
                "message": UNKNOWN_INTENT_MESSAGE,
            }

        raw_intent = analysis.get("intent")
        intent = normalize_intent(raw_intent)
        entities = analysis.get("entities", {}) or {}
        if not isinstance(entities, dict):
            entities = {}

        # 5. Chốt chặn Intent không xác định / nằm ngoài 7 intent v1 (KIỂM TRA TRƯỚC missing_info!)
        if intent == "khac" or not self.router.get_handler(intent):
            return _build_unknown_intent_response(
                user_id=user_id,
                text=raw_text,
                raw_intent=raw_intent,
                analysis=analysis,
            )

        if not structured:
            # 5b. Chốt chặn LLM đoán mò intent cho câu tán gẫu hoàn toàn không có thực thể & không có từ khóa giao dịch
            if not _has_meaningful_entity(entities) and not _TRANSACTION_HINT_PATTERN.search(input_to_model):
                return _build_unknown_intent_response(
                    user_id=user_id,
                    text=raw_text,
                    raw_intent=raw_intent,
                    analysis=analysis,
                )

            # Gắn lại dấu âm nếu LLM bỏ sót ("chi tiền điện -1000000") và điền số tiền duy nhất nếu LLM bỏ trống
            signed = restore_negative_numbers(entities, input_to_model)
            if signed != entities:
                entities = signed
                analysis = {**analysis, "entities": entities}

            filled = fill_missing_amount(intent, entities, input_to_model)
            if filled != entities:
                entities = filled
                analysis = {**analysis, "entities": entities}

            # 6. LLM báo thiếu thông tin (trên một trong 7 intent hợp lệ) -> validator kiểm tra lại
            missing_info = (
                self._missing_info(intent, entities, analysis)
                if analysis.get("status") == "error"
                else None
            )
            if missing_info:
                missing_fields, message = missing_info
                return {
                    "success": False,
                    "status": "need_information",
                    "user_id": user_id,
                    "intent": intent,
                    "missing_fields": missing_fields,
                    "message": message,
                    "analysis": analysis
                }

        # 6b. Bán nợ có hàng (product + quantity) luôn đi qua ban_hang để trừ kho
        llm_intent = intent
        intent, entities = resolve_credit_sale_intent(intent, entities)
        guessed_qty = entities.get("quantity")
        text_for_policy = "" if structured else input_to_model
        if not structured:
            entities = drop_unspoken_quantity(intent, entities, input_to_model)
        if intent in ("ban_hang", "mua_hang", "nhap_hang"):
            entities = {**entities, "payment": resolve_payment(entities.get("payment"), text_for_policy)}
        if not structured:
            entities = resolve_amount_paid(intent, entities, input_to_model)
        entities = resolve_total_price(intent, entities)
        llm_payment = (analysis.get("entities") or {}).get("payment")
        paid_found = entities.get("amount_paid") is not None or entities.get("amount_paid_ratio") is not None
        if (
            intent != llm_intent or entities.get("quantity") != guessed_qty
            or entities.get("payment") != llm_payment or paid_found
        ):
            analysis = {**analysis, "intent": intent, "entities": entities, "llm_intent": llm_intent}

        # 7. Router điều phối sang Intent Handler (đúng 1 trong 7 intent)
        handler_result = await self.router.route(
            intent=intent,
            user_id=user_id,
            entities=entities,
            text=raw_text
        )

        # 8. Lưu pending confirmation nếu handler trả về waiting_confirmation
        if (
            isinstance(handler_result, dict)
            and handler_result.get("status") == "waiting_confirmation"
        ):
            SessionStoreService.save_confirmation(
                session_key=user_id,
                data={
                    "intent": intent,
                    "payload": handler_result["payload"],
                },
                user_id=user_id,
            )

        return {
            "success": True,
            "user_id": user_id,
            "intent": intent,
            "analysis": analysis,
            "mcp_result": handler_result
        }
