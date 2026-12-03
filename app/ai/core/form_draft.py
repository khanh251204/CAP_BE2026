"""
Nhập nhanh giao dịch bằng biểu mẫu (/agent/form-drafts) cho đúng 7 intent cốt lõi của v1:
- Không tốn lượt gọi LLM.
- Dựng `entities` + câu mô tả tiếng Việt để đi qua đúng các bước Validator, Service, MCP và màn Xác nhận 2 pha như giọng nói.
"""
from typing import Optional

# Đúng 7 intent cốt lõi của v1 (kèm các alias tiếng Việt chuẩn)
FORM_INTENTS = {
    "ban_hang": "Bán",
    "mua_hang": "Nhập",
    "nhap_hang": "Nhập",
    "chi_phi": "Chi",
    "chi_tien": "Chi",
    "khach_ghi_no": "Ghi nợ khách",
    "ghi_no_khach_hang": "Ghi nợ khách",
    "thu_no_khach": "Thu nợ",
    "thu_no_khach_hang": "Thu nợ",
    "ghi_no_nha_cung_cap": "Ghi nợ nhà cung cấp",
    "ghi_no_ncc": "Ghi nợ nhà cung cấp",
    "ncc_ghi_no": "Ghi nợ nhà cung cấp",
    "tra_no_nha_cung_cap": "Trả nợ nhà cung cấp",
    "thu_no_nha_cung_cap": "Trả nợ nhà cung cấp",
    "tra_no_ncc": "Trả nợ nhà cung cấp",
}

_PAYMENT_TEXT = {
    "cash": "tiền mặt",
    "transfer": "chuyển khoản",
    "card": "thẻ",
    "debt": "chưa trả",
    "partial": "trả một phần",
}

_PAYMENT_PHRASE = {
    "cash": "tiền mặt",
    "transfer": "chuyển khoản",
    "card": "quẹt thẻ",
    "debt": "ghi nợ",
    "partial": "trả trước một phần",
}


def _num(v: Optional[float]) -> str:
    if v is None:
        return ""
    return str(int(v)) if float(v).is_integer() else str(v)


def _clean_item(it) -> dict:
    raw = {
        "product": getattr(it, "product", None),
        "product_id": getattr(it, "product_id", None),
        "quantity": getattr(it, "quantity", None),
        "unit": getattr(it, "unit", None),
        "price": getattr(it, "price", None),
        "total_price": getattr(it, "total_price", None),
    }
    return {k: (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if v not in (None, "")}


def build_entities(body) -> dict:
    """Chỉ giữ các trường có giá trị; đổi `payment` sang từ khóa tiếng Việt mà handler nhận diện."""
    raw_pay = (getattr(body, "payment", None) or "").strip().lower()
    e = {
        "product": body.product,
        "product_id": body.product_id,
        "quantity": body.quantity,
        "unit": body.unit,
        "price": body.price,
        "total_price": body.total_price,
        "amount_paid": getattr(body, "amount_paid", None),
        "customer": body.customer,
        "customer_id": body.customer_id,
        "supplier": body.supplier,
        "supplier_id": body.supplier_id,
        "category": body.category,
        "note": body.note,
        "date": body.date,
        "payment": _PAYMENT_TEXT.get(raw_pay, body.payment),
    }
    cleaned = {k: (v.strip() if isinstance(v, str) else v) for k, v in e.items() if v not in (None, "")}

    raw_items = getattr(body, "items", None) or []
    items = [_clean_item(it) for it in raw_items if _clean_item(it)]
    if len(items) == 1 and not cleaned.get("product"):
        cleaned.update(items[0])
    elif len(items) > 1:
        cleaned["items"] = items
    return cleaned


def describe(body) -> str:
    """Câu tiếng Việt mô tả giao dịch hiển thị trên màn Xác nhận và lưu vào `input_text`."""
    norm_intent = (body.intent or "").strip().lower()
    verb = FORM_INTENTS.get(norm_intent, "Giao dịch")
    parts = [verb]

    raw_items = getattr(body, "items", None) or []
    if raw_items:
        item_texts = []
        for it in raw_items:
            seg = []
            if it.quantity:
                seg.append(f"{_num(it.quantity)} {it.unit or ''}".strip())
            if it.product:
                seg.append(it.product.strip())
            if seg:
                item_texts.append(" ".join(seg))
        if item_texts:
            parts.append(", ".join(item_texts))
    else:
        if body.quantity:
            parts.append(f"{_num(body.quantity)} {body.unit or ''}".strip())
        if body.product:
            parts.append(body.product)

    if body.category:
        parts.append(body.category)
    who = body.customer or body.supplier
    if who:
        parts.append(who)
    if body.total_price:
        parts.append(f"{_num(body.total_price)}đ")
    elif body.price and not raw_items:
        parts.append(f"giá {_num(body.price)}đ" if body.quantity else f"{_num(body.price)}đ")

    raw_pay = (getattr(body, "payment", None) or "").strip().lower()
    pay = _PAYMENT_PHRASE.get(raw_pay)
    if pay:
        parts.append(pay)
    if getattr(body, "amount_paid", None):
        parts.append(f"(đã trả {_num(body.amount_paid)}đ)")
    return " ".join(p for p in parts if p).strip()


class FormReferenceNotFoundError(ValueError):
    """Ném ra khi ID sản phẩm / khách hàng / nhà cung cấp truyền từ form không tồn tại hoặc thuộc user khác."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def resolve_form_references(user_id: int, entities: dict) -> dict:
    """
    Khi giao diện chọn nhanh gửi sẵn `product_id`, `customer_id`, hoặc `supplier_id`:
    - Bắt buộc đối chiếu quyền sở hữu `user_id` thông qua tầng Service (chặn truy cập chéo tenant).
    - Tự điền tên chuẩn (`product`, `customer`, `supplier`) và `default_unit` nếu biểu mẫu chỉ gửi ID.
    - Không mở kết nối DB nếu biểu mẫu không truyền bất kỳ trường `*_id` nào.
    """
    if not isinstance(entities, dict):
        return {}

    has_product_id = bool(entities.get("product_id")) or any(
        isinstance(it, dict) and it.get("product_id") for it in (entities.get("items") or [])
    )
    has_customer_id = bool(entities.get("customer_id"))
    has_supplier_id = bool(entities.get("supplier_id"))

    if not (has_product_id or has_customer_id or has_supplier_id):
        return entities

    from app.configs.database import get_db_session
    from app.services.customer_service import CustomerService
    from app.services.inventory_service import InventoryService
    from app.services.supplier_service import SupplierService

    resolved = dict(entities)
    db = get_db_session()
    try:
        inv_svc = InventoryService(db) if has_product_id else None

        if resolved.get("product_id") and inv_svc is not None:
            pid = int(resolved["product_id"])
            stock_info = inv_svc.check_stock(user_id=user_id, payload={"product_id": pid})
            if not stock_info.get("success"):
                raise FormReferenceNotFoundError(
                    status="product_not_found",
                    message=stock_info.get("message") or f"Không tìm thấy sản phẩm (ID: {pid}) thuộc cửa hàng của bạn.",
                )
            resolved["product_id"] = stock_info["product_id"]
            if not resolved.get("product"):
                resolved["product"] = stock_info["product_name"]
            if not resolved.get("unit") and stock_info.get("default_unit"):
                resolved["unit"] = stock_info["default_unit"]

        if resolved.get("items") and inv_svc is not None:
            new_items = []
            for it in resolved["items"]:
                if not isinstance(it, dict) or not it.get("product_id"):
                    new_items.append(it)
                    continue
                pid = int(it["product_id"])
                stock_info = inv_svc.check_stock(user_id=user_id, payload={"product_id": pid})
                if not stock_info.get("success"):
                    raise FormReferenceNotFoundError(
                        status="product_not_found",
                        message=stock_info.get("message") or f"Không tìm thấy sản phẩm (ID: {pid}) thuộc cửa hàng của bạn.",
                    )
                updated_it = dict(it)
                updated_it["product_id"] = stock_info["product_id"]
                if not updated_it.get("product"):
                    updated_it["product"] = stock_info["product_name"]
                if not updated_it.get("unit") and stock_info.get("default_unit"):
                    updated_it["unit"] = stock_info["default_unit"]
                new_items.append(updated_it)
            resolved["items"] = new_items

        if has_customer_id:
            cid = int(resolved["customer_id"])
            cust = CustomerService.find_customer(user_id=user_id, db=db, customer_id=cid)
            if not cust:
                raise FormReferenceNotFoundError(
                    status="customer_not_found",
                    message=f"Không tìm thấy khách hàng (ID: {cid}) thuộc cửa hàng của bạn.",
                )
            resolved["customer_id"] = cust.customer_id
            if not resolved.get("customer"):
                resolved["customer"] = cust.customer_name

        if has_supplier_id:
            sid = int(resolved["supplier_id"])
            supp = SupplierService.find_supplier(user_id=user_id, db=db, supplier_id=sid)
            if not supp:
                raise FormReferenceNotFoundError(
                    status="supplier_not_found",
                    message=f"Không tìm thấy nhà cung cấp (ID: {sid}) thuộc cửa hàng của bạn.",
                )
            resolved["supplier_id"] = supp.supplier_id
            if not resolved.get("supplier"):
                resolved["supplier"] = supp.supplier_name

        return resolved
    finally:
        db.close()
