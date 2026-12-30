import asyncio
import importlib
import inspect
import time
from functools import lru_cache
from typing import Any, Optional

from app.ai.core.router import IntentRouter
from app.ai.intents.new_product_draft import (
    ASK_SALE_PRICE_KEY,
    SALE_PRICES_KEY,
    mark_import_unit_price,
    split_import_sale_price,
    split_sale_price_phrases,
)
from app.services.ai_feature_service import UserAIConfig, get_user_ai_config, locked_intent_message
from app.services.ai_usage_service import check_blocked
from app.ai.intents.missing_info import (
    drop_unspoken_price,
    drop_unspoken_quantity,
    fill_missing_amount,
    missing_message,
    restore_negative_numbers,
)
from app.services.session_store_service import SessionStoreService
from app.services.sales_policy import (
    resolve_amount_paid,
    resolve_credit_sale_intent,
    resolve_operating_cost_intent,
    resolve_payment,
    resolve_total_price,
)

UNKNOWN_INTENT_MESSAGE = (
    "Mình chưa hiểu bạn muốn ghi nghiệp vụ gì. Bạn nói rõ hơn giúp mình, ví dụ: "
    "\"bán 5 lon coca\", \"nhập 10 thùng bia giá 200k\", \"khách An trả nợ 500k tiền mặt\", "
    "\"chi tiền điện 500k\"."
)


CONFIRM_WORDS = {
    "có",
    "ok",
    "okay",
    "đồng ý",
    "được",
    "ừ",
    "uh",
    "yes"
}


@lru_cache(maxsize=64)
def _accepts_param(fn: Any, param_name: str) -> bool:
    try:
        return param_name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


class Agent:
    """
    AI Agent Orchestrator.
    Chịu trách nhiệm orchestration:
    Input -> LLM Analysis -> Intent -> Router -> Intent Handler -> Result.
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
        - Validator báo thiếu → (missing_fields, câu nhắc tiếng Việt có ví dụ).
        - Validator thấy đủ → None: chuyển tiếp cho handler kiểm tra tiếp (vd: số tiền nợ),
          handler có câu nhắc cụ thể hơn.
        Không bao giờ trả nguyên câu LLM tự viết (có thể là tiếng Anh: "Missing required field: price").
        """
        # Nhập hàng đã rõ sản phẩm: để handler tra danh mục rồi hỏi một lần đủ giá nhập + giá bán nếu là hàng mới
        if intent in ("mua_hang", "nhap_hang") and entities.get("product") and not entities.get("items"):
            return None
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
        # 1. Kiểm tra xác nhận nếu có pending confirmation
        normalized_text = text.strip().lower()
        if normalized_text in CONFIRM_WORDS:
            pending = SessionStoreService.get_confirmation(user_id)
            if pending:
                return {
                    "success": True,
                    "user_id": user_id,
                    "intent": pending["intent"],
                    "status": "confirmed",
                    "payload": pending["payload"]
                }

        # Đo từng bước (ms) + số truy vấn DB để biết chậm ở đâu; lưu vào _pipeline_timing.steps
        from app.utils import db_timing
        db_stats, db_token = db_timing.start()
        try:
            result = await self._run_measured(user_id, text, db_stats)
        finally:
            db_timing.stop(db_token)
        return result

    async def _run_measured(self, user_id: int, text: str, db_stats: dict) -> dict:
        t_start = time.perf_counter()
        steps: dict = {}

        def _mark(name: str, since: float) -> float:
            now = time.perf_counter()
            steps[name] = round((now - since) * 1000.0, 1)
            return now

        # 1b. Kiểm tra gói tính năng AI của tài khoản (cache RAM 30s; offload sang thread nếu miss cache)
        ai_config = await asyncio.to_thread(get_user_ai_config, user_id)
        t = _mark("config_ms", t_start)
        if ai_config.is_ai_locked:
            return {
                "success": False,
                "status": "feature_locked",
                "code": "AI_FEATURE_LOCKED",
                "user_id": user_id,
                "intent": "khac",
                "message": "Tài khoản chưa được kích hoạt chức năng trợ lý AI. Vui lòng nâng cấp gói hoặc liên hệ quản trị viên.",
            }

        # Gói hết hạn hoặc hết lượt câu AI hôm nay (cache RAM 30s)
        blocked = await asyncio.to_thread(check_blocked, ai_config)
        if blocked:
            return {
                "success": False,
                "status": "feature_locked",
                "code": blocked[0],
                "user_id": user_id,
                "intent": "khac",
                "message": blocked[1],
            }

        # 1c. Giá bán do app điền ở bước "Còn thiếu: Giá bán" (cụm "giá bán 150000 đồng"): tách khỏi câu trước khi gửi LLM
        # để không bị nhầm với giá nhập, rồi gắn lại vào entities sau khi LLM phân tích.
        text, sale_prices = split_sale_price_phrases(text)

        # 2. Normalization RAG (Kiến trúc mới nhất)
        knowledge = ""
        input_to_model = text
        
        if self.rag:
            try:
                # Chuẩn hóa regex thay vì dùng nhúng vector chậm chạp
                normalized_text, _ = await asyncio.to_thread(
                    self.rag.normalize,
                    text
                )
                input_to_model = normalized_text
            except AttributeError:
                # Dự phòng nếu self.rag là phiên bản quá cũ chưa có hàm normalize
                pass
        # Người dùng nói luôn giá bán ("... giá 30 nghìn, giá bán 50 nghìn"): sau chuẩn hoá mới ra "50000 đồng"
        if not sale_prices:
            input_to_model, sale_prices = split_import_sale_price(input_to_model)
        if len(sale_prices) == 1:
            input_to_model = mark_import_unit_price(input_to_model, sale_prices[0])
        t = _mark("normalize_ms", t)
        db_before_llm = dict(db_stats)

        # 3. LLM Analysis (truyền system_prompt rút gọn theo gói của user nếu có giới hạn)
        pruned_prompt = ai_config.build_system_prompt()
        if pruned_prompt is not None and _accepts_param(self.llm.analyze_transaction, "system_prompt"):
            analysis = await asyncio.to_thread(
                self.llm.analyze_transaction,
                input_to_model,
                knowledge,
                pruned_prompt,
            )
        else:
            analysis = await asyncio.to_thread(
                self.llm.analyze_transaction,
                input_to_model,
                knowledge
            )

        t = _mark("llm_ms", t)

        if isinstance(analysis, dict) and analysis.get("intent") in ("mua_hang", "nhap_hang"):
            ents = dict(analysis.get("entities") or {})
            ents[ASK_SALE_PRICE_KEY] = True  # nhập bằng giọng nói / câu chữ: sản phẩm mới phải có giá bán
            if sale_prices:
                ents[SALE_PRICES_KEY] = sale_prices
            analysis = {**analysis, "entities": ents}

        result = await self._handle_analysis(user_id, text, input_to_model, analysis, ai_config=ai_config)
        _mark("handler_ms", t)
        steps["total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 1)
        steps["db_queries"] = db_stats["db_queries"]
        steps["db_ms"] = round(db_stats["db_ms"], 1)
        steps["db_queries_before_llm"] = db_before_llm["db_queries"]
        if isinstance(result, dict):
            result["_timing"] = steps  # route lấy ra (pop) để lưu, không trả về app
        return result

    async def run_structured(
        self,
        user_id: int,
        intent: str,
        entities: dict,
        text: str = "",
    ) -> dict:
        """
        Nhập bằng biểu mẫu (không qua LLM): app gửi sẵn intent + entities đã chọn.
        Đi qua đúng các bước sau LLM (chuẩn hóa, validator, handler, lưu bản nháp)
        nên kết quả cùng dạng với `run` và dùng chung màn Xác nhận.
        """
        analysis = {
            "intent": intent,
            "entities": dict(entities or {}),
            "status": "success",
            "original_text": text,
            "input_source": "FORM",
        }
        ai_config = await asyncio.to_thread(get_user_ai_config, user_id)
        return await self._handle_analysis(
            user_id, text, text, analysis, structured=True, ai_config=ai_config
        )

    async def _handle_analysis(
        self,
        user_id: int,
        text: str,
        input_to_model: str,
        analysis: Any,
        structured: bool = False,
        ai_config: Optional[UserAIConfig] = None,
    ) -> dict:
        # structured=True: dữ liệu từ biểu mẫu là chính xác, không cần các bước "sửa lỗi LLM" dựa trên câu chữ
        cfg = ai_config or get_user_ai_config(user_id)
        # 4. Kiểm tra format kết quả phân tích
        if not isinstance(analysis, dict):
            return {
                "success": False,
                "message": "LLM trả về không hợp lệ"
            }

        intent = analysis.get("intent")
        entities = analysis.get("entities", {}) or {}
        # LLM hay bỏ dấu âm ("chi tiền điện -1000000" -> 1000000): gắn lại để validator báo "phải lớn hơn 0"
        signed = entities if structured else restore_negative_numbers(entities, input_to_model)
        if signed != entities:
            entities = signed
            analysis = {**analysis, "entities": entities}
        # "Đóng tiền chỗ bán 100k" bị hiểu thành trả nợ nhà cung cấp -> chi phí
        if not structured:
            fixed_intent, entities = resolve_operating_cost_intent(intent, entities, input_to_model)
            if fixed_intent != intent:
                analysis = {**analysis, "intent": fixed_intent, "entities": entities, "llm_intent": intent}
                intent = fixed_intent
        # LLM bỏ trống số tiền ở nghiệp vụ chỉ có tiền (thu / trả / ghi nợ, chi phí): lấy số duy nhất trong câu.
        # Số âm giữ nguyên dấu để handler cảnh báo, không tự đổi thành dương.
        filled = entities if structured else fill_missing_amount(intent, entities, input_to_model)
        if filled != entities:
            entities = filled
            analysis = {**analysis, "entities": entities}

        # 4c. Chặn sớm nếu LLM trả về intent nằm ngoài gói được phép của tài khoản
        if intent and intent != "khac" and self.router.get_handler(intent) and not cfg.is_intent_allowed(intent):
            return {
                "success": False,
                "status": "feature_locked",
                "code": "INTENT_NOT_ALLOWED",
                "user_id": user_id,
                "intent": intent,
                "analysis": analysis,
                "message": locked_intent_message(intent, cfg.plan_code),
            }

        # 5. LLM Error (thiếu field) — intent lạ được xử lý ở bước 6
        missing_info = (
            self._missing_info(intent, entities, analysis)
            if analysis.get("status") == "error" and self.router.get_handler(intent)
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

        # 6. Intent Khác / Không xác định / LLM tự đặt ra intent không tồn tại
        if intent == "khac" or not self.router.get_handler(intent):
            if intent != "khac":
                analysis = {**analysis, "intent": "khac", "llm_intent": intent}
            return {
                "success": False,
                "status": "unknown_intent",
                "user_id": user_id,
                "intent": "khac",
                "analysis": analysis,
                "message": UNKNOWN_INTENT_MESSAGE
            }

        # 6b. Bán nợ có hàng (product + quantity) luôn đi qua ban_hang để trừ kho,
        # kể cả khi LLM phân loại là khach_ghi_no
        llm_intent = intent
        intent, entities = resolve_credit_sale_intent(intent, entities, None if structured else input_to_model)
        # LLM tự đoán quantity (vd "Bán lốc sữa chua 50000" -> 1): bỏ đi để validator hỏi lại số lượng.
        # Phải chạy trước resolve_total_price, nếu không đơn giá bị tính từ số lượng đoán.
        guessed_qty = entities.get("quantity")
        if not structured:
            entities = drop_unspoken_quantity(intent, entities, input_to_model)
            entities = drop_unspoken_price(intent, entities, input_to_model)
        # Câu có "chưa trả tiền", "ghi nợ", "bán chịu"... -> bán / nhập NỢ (payment = PENDING), dù LLM bỏ sót
        if not structured and intent in ("ban_hang", "mua_hang", "nhap_hang"):
            entities = {**entities, "payment": resolve_payment(entities.get("payment"), input_to_model)}
        # "mới trả 20k", "đưa trước 200k còn lại ghi nợ", "trả một nửa" -> số tiền / tỉ lệ đã trả (phần còn lại ghi nợ)
        if not structured:
            entities = resolve_amount_paid(intent, entities, input_to_model)
        # Form "Chọn nhanh": price đã là đơn giá, không đoán lại từ câu mô tả (vẫn suy price từ total_price)
        entities = resolve_total_price(intent, entities, None if structured else input_to_model)
        llm_payment = (analysis.get("entities") or {}).get("payment")
        paid_found = entities.get("amount_paid") is not None or entities.get("amount_paid_ratio") is not None
        if (
            intent != llm_intent or entities.get("quantity") != guessed_qty
            or entities.get("payment") != llm_payment or paid_found
        ):
            analysis = {**analysis, "intent": intent, "entities": entities, "llm_intent": llm_intent}

        # 6c. Kiểm tra lại sau khi resolve_credit_sale_intent (tránh chuyển sang intent ngoài gói)
        if intent != llm_intent and not cfg.is_intent_allowed(intent):
            return {
                "success": False,
                "status": "feature_locked",
                "code": "INTENT_NOT_ALLOWED",
                "user_id": user_id,
                "intent": intent,
                "analysis": analysis,
                "message": locked_intent_message(intent, cfg.plan_code),
            }

        # 7. Router điều phối sang Intent Handler
        handler_result = await self.router.route(
            intent=intent,
            user_id=user_id,
            entities=entities,
            text=text
        )

        # 8. Lưu pending confirmation nếu handler trả về waiting_confirmation
        if handler_result.get("status") == "waiting_confirmation":
            SessionStoreService.save_confirmation(
                session_key=user_id,
                data={
                    "intent": intent,
                    "payload": handler_result["payload"]
                },
                user_id=user_id
            )

        # 9. Return
        return {
            "success": True,
            "user_id": user_id,
            "intent": intent,
            "analysis": analysis,
            "mcp_result": handler_result
        }
