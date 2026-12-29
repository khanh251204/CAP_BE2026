"""
Xác định khách hàng / nhà cung cấp của câu lệnh TRƯỚC khi vào handler.

- Tìm được đúng một người -> gắn customer_id / supplier_id, handler không phải tìm lại.
- Nhiều người trùng tên -> trả danh sách cho người dùng chọn và cất lại phần đã phân tích, để khi chọn
  xong KHÔNG phải gọi LLM lần nữa (xem Agent.resume_with_party).
"""
import logging
import uuid
from typing import Any, Dict, Optional, Tuple

from app.configs.database import get_db_session
from app.repositories.inventory.inventory_lookup_repo import AmbiguousMatchError
from app.services.party_match_service import (
    CUSTOMER,
    LABELS,
    SUPPLIER,
    find_party,
    get_party,
    party_id,
    party_name,
    pick_from_text,
)
from app.services.session_store_service import SessionStoreService

logger = logging.getLogger(__name__)

PARTY_OF_INTENT = {
    "ban_hang": CUSTOMER,
    "khach_ghi_no": CUSTOMER,
    "ghi_no_khach_hang": CUSTOMER,
    "thu_no_khach": CUSTOMER,
    "thu_no_khach_hang": CUSTOMER,
    "mua_hang": SUPPLIER,
    "nhap_hang": SUPPLIER,
    "ghi_no_nha_cung_cap": SUPPLIER,
    "ncc_ghi_no": SUPPLIER,
    "tra_no_nha_cung_cap": SUPPLIER,
    "tra_no_ncc": SUPPLIER,
}
_NAME_KEYS = {CUSTOMER: ("customer", "customer_name"), SUPPLIER: ("supplier", "supplier_name", "vendor")}


def choice_key(user_id: int) -> str:
    return f"{user_id}:party_choice"


def resolve_party(
    user_id: int, intent: str, entities: dict, text: str, key: Optional[str] = None
) -> Tuple[dict, Optional[str], Optional[dict]]:
    """
    Trả về (entities, mô tả của người đã xác định, lỗi).
    `key`: chỗ cất lượt chọn riêng khi câu có nhiều giao dịch.
    `lỗi` khác None là kết quả handler trả ngay cho app (hỏi chọn người / người không thuộc cửa hàng).
    """
    kind = PARTY_OF_INTENT.get(intent)
    if not kind:
        return entities, None, None
    id_key = f"{kind}_id"
    name = next((entities[k] for k in _NAME_KEYS[kind] if str(entities.get(k) or "").strip()), None)
    if not entities.get(id_key) and not name:
        return entities, None, None

    db = get_db_session()
    try:
        if entities.get(id_key):
            row = get_party(db, user_id, kind, entities[id_key])
            if not row:
                return entities, None, {
                    "success": False,
                    "status": f"{kind}_not_found",
                    "intent": intent,
                    "message": f"{LABELS[kind].capitalize()} không tồn tại hoặc không thuộc cửa hàng của bạn.",
                }
        else:
            try:
                row = find_party(db, user_id, kind, name)
            except AmbiguousMatchError as amb:
                picked = pick_from_text(amb.options, text)
                if not picked:
                    return entities, None, _ask(user_id, intent, kind, entities, text, amb, key)
                row = get_party(db, user_id, kind, picked["id"])
            if not row:
                return entities, None, None  # chưa có người này: handler hỏi tạo mới hoặc báo không tìm thấy
        note = (row.note or "").strip() or None
        return {**entities, id_key: party_id(row), kind: party_name(row)}, note, None
    finally:
        db.close()


def _ask(user_id: int, intent: str, kind: str, entities: dict, text: str, amb: AmbiguousMatchError, key: Optional[str] = None) -> dict:
    choice_id = uuid.uuid4().hex
    SessionStoreService.save_confirmation(
        session_key=key or choice_key(user_id),
        data={
            "intent": intent, "kind": kind, "entities": entities, "text": text,
            "choice_id": choice_id, "option_ids": [o["id"] for o in amb.options],
        },
        user_id=user_id,
    )
    return {
        "success": False,
        "status": "need_information",
        "intent": intent,
        "missing_fields": [kind],
        "candidates": amb.candidates,
        "party_choice": {"choice_id": choice_id, "kind": kind, "query": amb.query, "options": amb.options},
        "message": str(amb),
    }


def load_choice(user_id: int, choice_id: str, chosen_id: int, key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Phần đã phân tích đang chờ chọn người; None nếu hết hạn, đã có câu mới, hoặc id không nằm trong danh sách đã hỏi."""
    saved = SessionStoreService.get_confirmation(key or choice_key(user_id))
    if not saved or saved.get("choice_id") != choice_id or chosen_id not in (saved.get("option_ids") or []):
        return None
    return saved


def show_party_note(intent: str, result: dict, note: Optional[str]) -> dict:
    """Ghi mô tả vào câu xác nhận và payload để người dùng thấy đúng "Chị Lan" nào."""
    kind = PARTY_OF_INTENT.get(intent)
    payload = result.get("payload")
    if not note or not kind or result.get("status") != "waiting_confirmation" or not isinstance(payload, dict):
        return result
    name = payload.get(f"{kind}_name")
    message = str(result.get("message") or "")
    if name:
        message = message.replace(str(name), f"{name} ({note})", 1)
    return {**result, "message": message, "payload": {**payload, f"{kind}_note": note}}
