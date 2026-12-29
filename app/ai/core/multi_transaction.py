"""
Nhiều giao dịch trong một câu: "bán 5 coca cho chị Lan 50k với chi 200k tiền điện".

LLM trả `transactions`, mỗi phần có đoạn câu riêng (`text`). Mỗi phần đi lại đúng các bước kiểm tra của câu
một giao dịch, dựa trên đoạn câu của nó để số tiền / cách trả của việc này không lẫn sang việc kia.
Mỗi phần có một bản nháp riêng (draft_id) nên lưu, sửa, bỏ độc lập; phần lỗi không chặn phần khác.
"""
import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from app.ai.intents.new_product_draft import ASK_SALE_PRICE_KEY, split_import_sale_price
from app.services.session_store_service import SessionStoreService

logger = logging.getLogger(__name__)

MAX_TRANSACTIONS = 3
DRAFT_TTL_SECONDS = 1800  # nhiều phiếu nên cần lâu hơn 10 phút của câu một giao dịch
STATUS = "multi_transaction"
IMPORT_INTENTS = ("mua_hang", "nhap_hang")
# Không phải giao dịch để lưu, hoặc có màn riêng: mời người dùng nói riêng thay vì lặng lẽ bỏ qua
SAY_ALONE_INTENTS = {"tra_cuu", "bao_cao", "tim_san_pham", "chot_so", "khai_dinh_muc"}

_DRAFT_ID = re.compile(r"^[0-9a-f]{32}$")
_NUMBER = re.compile(r"\d[\d.,]*")


def valid_draft_id(draft_id: Any) -> bool:
    return isinstance(draft_id, str) and bool(_DRAFT_ID.match(draft_id))


# Mã người dùng luôn đứng cuối: SessionStore dựa vào đó để tách phiên của từng nhân viên trong cùng cửa hàng
def draft_key(user_id: int, draft_id: str) -> str:
    return f"tx:{draft_id}:{user_id}"


def draft_choice_key(user_id: int, draft_id: str) -> str:
    return f"choice:{draft_id}:{user_id}"


def _redo_key(user_id: int, draft_id: str) -> str:
    return f"redo:{draft_id}:{user_id}"


def extract_transactions(analysis: Any) -> List[Dict[str, Any]]:
    """Các giao dịch LLM tách được; [] khi câu chỉ có một giao dịch (kể cả khi LLM bọc một giao dịch vào danh sách)."""
    raw = analysis.get("transactions") if isinstance(analysis, dict) else None
    if not isinstance(raw, list):
        return []
    parts = [
        {
            "intent": p["intent"].strip(),
            "entities": p["entities"] if isinstance(p.get("entities"), dict) else {},
            "text": str(p.get("text") or "").strip(),
        }
        for p in raw
        if isinstance(p, dict) and isinstance(p.get("intent"), str) and p["intent"].strip()
    ]
    return parts if len(parts) > 1 else []


def unwrap_single(analysis: Any) -> Any:
    """LLM bọc đúng một giao dịch vào `transactions`: đưa về dạng một giao dịch như cũ."""
    raw = analysis.get("transactions") if isinstance(analysis, dict) else None
    if not isinstance(analysis, dict) or "transactions" not in analysis:
        return analysis
    rest = {k: v for k, v in analysis.items() if k != "transactions"}
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict) and not any((rest.get("entities") or {}).values()):
        rest["intent"] = raw[0].get("intent") or rest.get("intent")
        rest["entities"] = raw[0].get("entities") if isinstance(raw[0].get("entities"), dict) else {}
    return rest


def _numbers(text: str) -> set:
    return {re.sub(r"[.,]", "", n) for n in _NUMBER.findall(text or "")}


def is_grounded(part_text: str, sentence: str) -> bool:
    """Đoạn câu LLM chép ra có đúng là của người dùng không: mọi con số đều phải có trong câu gốc."""
    return bool(part_text) and _numbers(part_text) <= _numbers(sentence)


def _say_alone(user_id: int, intent: Optional[str], message: str) -> dict:
    return {"success": False, "status": "say_alone", "user_id": user_id, "intent": intent or "khac", "message": message}


def _is_draft(result: dict) -> bool:
    return (result.get("mcp_result") or {}).get("status") == "waiting_confirmation"


def _import_entities(entities: dict, text: str, sale_price: Optional[float]) -> dict:
    price = split_import_sale_price(text)[1] or sale_price
    return {**entities, ASK_SALE_PRICE_KEY: True, **({"sale_price": price} if price else {})}


async def run_one(agent: Any, user_id: int, saved: dict, draft_id: str, ai_config: Any = None) -> dict:
    """Chạy một phần qua các bước như câu một giao dịch; lỗi bất ngờ chỉ làm hỏng phần này."""
    source = {k: saved.get(k) for k in ("voice_id", "input_method")}
    try:
        result = await agent.handle_part(user_id, saved, draft_id, source, ai_config)
    except Exception:
        logger.error("Lỗi khi xử lý một giao dịch trong câu nhiều giao dịch", exc_info=True)
        result = {
            "success": False, "status": "error", "user_id": user_id, "intent": saved["intent"],
            "message": "Chưa xử lý được giao dịch này. Bạn thử lại giúp mình.",
        }
    if not _is_draft(result) and not (result.get("mcp_result") or {}).get("party_choice"):
        # Giữ phần đã phân tích: lưu phiếu trước xong (vd vừa nhập hàng) thì kiểm tra lại không tốn lượt AI
        SessionStoreService.save_confirmation(_redo_key(user_id, draft_id), saved, user_id, DRAFT_TTL_SECONDS)
    return {**result, "draft_id": draft_id, "text": saved["text"]}


async def run_transactions(
    agent: Any, user_id: int, sentence: str, analysis: dict, parts: List[dict],
    sale_price: Optional[float], source: dict, ai_config: Any,
) -> dict:
    """Tạo bản nháp cho từng giao dịch. `sentence`: câu đã chuẩn hóa mà LLM nhận được."""
    imports = [p for p in parts if p["intent"] in IMPORT_INTENTS]
    results = []
    for i, part in enumerate(parts):
        text, draft_id = part["text"], uuid.uuid4().hex
        entities = part["entities"]
        if part["intent"] in IMPORT_INTENTS:
            entities = _import_entities(entities, text, sale_price if len(imports) == 1 else None)
        if i >= MAX_TRANSACTIONS or part["intent"] in SAY_ALONE_INTENTS:
            message = (
                f"Mỗi câu ghi được tối đa {MAX_TRANSACTIONS} giao dịch. Bạn nói riêng việc này giúp mình."
                if i >= MAX_TRANSACTIONS else "Việc này bạn nói riêng một câu giúp mình."
            )
            results.append({**_say_alone(user_id, part["intent"], message), "draft_id": draft_id, "text": text})
            continue
        saved = {
            "intent": part["intent"], "entities": entities, "text": text or sentence,
            # Đoạn câu không khớp câu gốc: chỉ tin entities, không suy số tiền / cách trả từ chữ
            "structured": not is_grounded(text, sentence),
            **source,
        }
        results.append(await run_one(agent, user_id, saved, draft_id, ai_config))
    return {
        "success": True,
        "status": STATUS,
        "user_id": user_id,
        "intent": results[0]["intent"],
        "analysis": analysis,
        "message": f"Câu này có {len(results)} giao dịch.",
        "transactions": results,
    }


async def recheck(agent: Any, user_id: int, draft_id: str) -> Optional[dict]:
    """Kiểm tra lại một phần bị lỗi mà không gọi AI (vd: thiếu hàng, vừa lưu xong phiếu nhập). None nếu đã hết hạn."""
    if not valid_draft_id(draft_id):
        return None
    saved = SessionStoreService.get_confirmation(_redo_key(user_id, draft_id))
    if not saved:
        return None
    result = await run_one(agent, user_id, saved, draft_id)
    if _is_draft(result):
        SessionStoreService.delete_confirmation(_redo_key(user_id, draft_id))
    return result
