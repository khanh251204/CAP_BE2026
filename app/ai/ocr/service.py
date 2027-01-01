"""
OCR hóa đơn nhập hàng: ảnh -> văn bản -> items[] -> đối chiếu danh mục -> bản nháp chờ xác nhận.

Cùng khuôn hai pha của giọng nói: dựng nháp, lưu SessionStoreService (waiting_confirmation),
người dùng xác nhận qua POST /agent/pending-action/confirmation (intent mua_hang, payload.items).
Bản nháp chưa tin cậy (dòng lệch, hàng chưa có trong danh mục) trả need_review: vẫn lưu phiên chờ nhưng
app bắt buộc gửi lại items đã sửa, và backend kiểm lại từng dòng trước khi ghi.
"""
import logging
import re
import uuid
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.ai.ocr import preprocess
from app.ai.ocr.diacritics import restore_diacritics
from app.ai.ocr import engine
from app.ai.ocr.receipt_parser import parse_receipt
from app.ai.ocr.text_utils import extract_total, numbers, strip_accents
from app.models.product_model import Product
from app.repositories.inventory.inventory_lookup_repo import AmbiguousMatchError, InventoryLookupRepository
from app.services.new_product_service import (
    FLOW_PURCHASE,
    FLOW_SALE,
    NEW_PRODUCT_KEY,
    build_spec,
    can_create_on_flow,
    default_product_type,
)
from app.services.sales_policy import get_user_business_type
from app.services.session_store_service import SessionStoreService

logger = logging.getLogger(__name__)

INTENT = "mua_hang"


FUZZY_MIN = 0.85      # giống ít nhất 85% khi đã bỏ dấu và khoảng trắng
FUZZY_MARGIN = 0.05   # và hơn hẳn món giống thứ hai


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", strip_accents((name or "").lower()))


def find_similar(names: List[str], catalog: List[Tuple[int, str]]) -> Tuple[Optional[int], bool]:
    """
    Món trong danh mục gần giống tên máy đọc -> (product_id, có nhiều món giống ngang nhau không).
    Quy cách phải trùng: "Pepsi 320ml" không khớp "Pepsi 330ml".
    """
    keys = [(k, set(numbers(n))) for n in names for k in [_name_key(n)] if len(k) >= 4]
    scored = []
    for pid, title in catalog:
        key, digits = _name_key(title), set(numbers(title))
        score = max((SequenceMatcher(None, k, key, autojunk=False).ratio() for k, d in keys if d == digits), default=0)
        if score >= FUZZY_MIN:
            scored.append((score, pid))
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][0] - scored[1][0] < FUZZY_MARGIN:
        return None, True
    return (scored[0][1], False) if scored else (None, False)


def _match_products(db: Session, user_id: int, items: List[Dict[str, Any]]) -> None:
    """
    Gắn product_id cho từng dòng theo danh mục CỦA user. Gắn match = matched | not_found | ambiguous.
    Khớp gần giống thì kèm fuzzy=True để người dùng xem lại; product_name là tên trong danh mục.
    """
    repo = InventoryLookupRepository(db)
    catalog = db.query(Product.product_id, Product.product_name).filter(
        Product.user_id == user_id, Product.is_active.is_(True)).all()
    titles = {pid: title for pid, title in catalog}
    for it in items:
        try:
            pid = repo.get_product_id_by_name(user_id=user_id, name=it["name"])
        except AmbiguousMatchError:
            it["match"], it["product_id"] = "ambiguous", None
            continue
        many = False
        if not pid:
            pid, many = find_similar([it["name"], it.get("name_raw") or ""], catalog)
            it["fuzzy"] = bool(pid)
        it["product_id"] = pid
        it["product_name"] = titles.get(pid)
        it["match"] = "matched" if pid else "ambiguous" if many else "not_found"


def _draft_payload(parsed: Dict[str, Any], text: str, business_type: Optional[str] = None) -> Dict[str, Any]:
    items = [{
        "product_id": i["product_id"],
        "product_name": i["name"],
        "quantity": i["quantity"],
        "unit": i["unit"],
        "unit_price": i["unit_price"],
    } for i in parsed["items"]]
    return {
        "items": items,
        "total_amount": parsed["computed_total"],
        # Tên cửa hàng in trên phiếu chỉ để gợi ý: import_goods từ chối supplier_name chưa có trong danh bạ,
        # nên app chọn nhà cung cấp (supplier_id) rồi gửi kèm bản sửa
        "merchant": parsed.get("merchant"),
        "date": parsed.get("date"),
        "input_text": text,
        "source": "OCR",
        # Cho phép tự thêm sản phẩm mới vào danh mục khi người dùng bấm xác nhận phiếu nhập
        NEW_PRODUCT_KEY: build_spec(
            name="",
            unit=None,
            sale_price=None,
            product_type=default_product_type(FLOW_PURCHASE, business_type),
        ),
    }


def as_sale(db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Phiếu quét người dùng chọn là hóa đơn BÁN: hàng mới chỉ được thêm khi loại hình cho phép (quán, dịch vụ)."""
    sale = {k: v for k, v in payload.items() if k != NEW_PRODUCT_KEY}
    business_type = get_user_business_type(db, user_id)
    if can_create_on_flow(FLOW_SALE, business_type):
        sale[NEW_PRODUCT_KEY] = build_spec(
            name="", unit=None, sale_price=None,
            product_type=default_product_type(FLOW_SALE, business_type), price_from_item=True)
    return sale


def check_image(image_bytes: bytes, allow_low_quality: bool = False) -> Tuple[Any, Dict[str, Any], Optional[Dict[str, Any]]]:
    """
    Bước nhanh (< 1 giây), chạy ngay trong request: đọc ảnh + cổng chất lượng.
    Trả (ảnh đã xử lý, chất lượng, kết quả trả ngay nếu ảnh bị chặn).
    """
    image, quality = preprocess.prepare(image_bytes, crop=False)
    if not quality["ok"] and not allow_low_quality:
        return image, quality, {"success": False, "status": "poor_quality", "quality": quality,
                                "message": " ".join(quality["messages"])}
    return image, quality, None


def process_image(user_id: int, image: Any, quality: Dict[str, Any], db: Session) -> Dict[str, Any]:
    """Bước nặng (OCR + LLM + đối chiếu danh mục), chạy ở luồng nền."""
    ocr = engine.extract_text(image)
    from app.configs.settings import settings
    # PP-OCRv6 rơi cả chữ chứ không chỉ mất dấu: sửa tên luôn trong bước tách dòng hàng, đỡ một lần gọi LLM
    fix_names = ocr.get("engine") == "ppocr"
    restore = settings.OCR_RESTORE_DIACRITICS and not fix_names
    fixed = restore_diacritics(ocr["text"], enabled=restore)
    text = fixed["text"]
    if not text.strip():
        return {"success": False, "status": "ocr_empty", "quality": quality,
                "message": "Không đọc được chữ nào trên ảnh, bạn chụp lại rõ hơn nhé."}

    parsed = parse_receipt(text, extract_total(text), fix_names=fix_names)
    _match_products(db, user_id, parsed["items"])

    from app.ai.ocr.diacritics import RESTORE_MODEL
    from app.ai.ocr.receipt_parser import PARSE_MODEL
    logger.info(
        "[OCR] Hoàn tất user_id=%s | engine=%s | model=%s | diacritics=%s | parser=%s | items=%d | latency_ms=%s",
        user_id,
        ocr.get("engine"),
        ocr.get("model"),
        RESTORE_MODEL if restore else "off",
        PARSE_MODEL,
        len(parsed["items"]),
        ocr.get("latency_ms"),
    )

    scan_id = uuid.uuid4().hex  # nối ảnh, kết quả đọc và phiếu đã duyệt trong data lake
    result: Dict[str, Any] = {
        "intent": INTENT,
        "scan_id": scan_id,
        "quality": quality,
        "ocr": {
            "text": text,
            "text_original": ocr["text"],
            "n_tiles": ocr["n_tiles"],
            "engine": ocr.get("engine"),
            "model": ocr.get("model"),
            "latency_ms": ocr["latency_ms"],
            "confidence": ocr.get("confidence"),
            "diacritics_restored": fixed["changed"],
        },
        "receipt": parsed,
    }

    items = parsed["items"]
    reliable = (
        parsed["parsed"] and items
        and not parsed["warnings"]
        and all(i["match"] == "matched" and not i.get("fuzzy") for i in items)
    )
    reasons = list(parsed["warnings"])
    if any(i["match"] != "matched" for i in items):
        reasons.append("unmatched_products")
    if any(i.get("fuzzy") for i in items):
        reasons.append("fuzzy_products")
    if not items:
        reasons.append("no_items")

    # Có dòng đọc được thì luôn lưu phiên chờ xác nhận để app sửa rồi gửi lại qua
    # POST /agent/pending-action/confirmation (corrected_transaction.items). Bản sửa luôn được kiểm lại
    # từng dòng ở AgentConfirmService, nên không ghi sổ được khi còn dòng thiếu / sai.
    if items:
        bt = get_user_business_type(db, user_id)
        payload = _draft_payload(parsed, text, business_type=bt)
        payload["scan_id"] = scan_id
        SessionStoreService.save_confirmation(
            session_key=user_id,
            data={"intent": INTENT, "payload": payload, "input_method": "MANUAL"},
            user_id=user_id)
        result["payload"] = payload
    if not reliable:
        return {"success": True, "status": "need_review", "review_reasons": reasons,
                "message": "Mình đọc được hóa đơn nhưng cần bạn kiểm tra lại một số dòng trước khi ghi.", **result}
    return {"success": True, "status": "waiting_confirmation", "message": "Vui lòng xác nhận phiếu nhập hàng",
            **result}


def scan_receipt(user_id: int, image_bytes: bytes, db: Session, allow_low_quality: bool = False) -> Dict[str, Any]:
    """Chạy trọn hai bước một lần (dùng trong test / script)."""
    image, quality, early = check_image(image_bytes, allow_low_quality)
    return early or process_image(user_id, image, quality, db)
