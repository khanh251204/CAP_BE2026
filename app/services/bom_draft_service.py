"""
Bản nháp định mức (BOM) từ câu nói: "một ly cà phê sữa gồm 20 g cà phê và 30 ml sữa đặc".

CHỈ ĐỌC, không ghi DB. App mở màn khai định mức đã điền sẵn, người dùng xem lại rồi lưu qua
PUT /products/{id}/bom (BomService.replace_bom kiểm tra lại toàn bộ).
- Chỉ ghép với món (FINISHED_GOOD) và nguyên liệu (RAW_MATERIAL) đang có; không tự tạo sản phẩm.
- Trùng tên / không rõ thì báo lại, không đoán.
"""
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.product_model import Product
from app.services.duplicate_guard import normalize_name
from app.services.product_unit_service import units_by_product
from app.services.sales_policy import (
    get_user_business_type,
    is_unit_valid,
    normalize_product_type,
    unit_key,
    unit_ratio,
)

FINISHED, RAW = "FINISHED_GOOD", "RAW_MATERIAL"
_TYPE_LABEL = {FINISHED: "thành phẩm", RAW: "nguyên liệu", "RESALE": "hàng bán lại"}
MAX_CANDIDATES = 5
# Các đơn vị app cho chọn (VoiceCashBook/src/utils/units.ts SUGGESTED)
_APP_UNITS = ("g", "lạng", "kg", "ml", "lít", "cm", "tấc", "m")


def _match(name: str, products: List[Product]) -> List[Product]:
    """Đúng tên trước, rồi tên chứa cụm từ đã nói (so theo từng tiếng, "trà" không khớp "trang")."""
    key = normalize_name(name)
    if not key:
        return []
    exact = [p for p in products if normalize_name(p.product_name) == key]
    return exact or [p for p in products if f" {key} " in f" {normalize_name(p.product_name)} "]


def _positive(value: Any) -> Optional[Decimal]:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() and number > 0 else None


def _resolve_amount(
    quantity: Optional[Decimal], unit: Optional[str], stock_unit: Optional[str], extra: Optional[list]
) -> Tuple[Optional[Decimal], str, Optional[str]]:
    """(lượng, đơn vị app hiểu, lời nhắc). Đơn vị không quy đổi được thì để trống lượng, không đoán."""
    stock = stock_unit or ""
    if quantity is None:
        return None, stock, "chưa nói lượng"
    if not unit:
        return quantity, stock, f"chưa nói đơn vị, đang tính theo {stock}" if stock else None
    if not stock or is_unit_valid(unit, stock):
        return quantity, stock or unit, None
    own = next((u["unit_name"] for u in extra or [] if unit_key(u.get("unit_name")) == unit_key(unit)), None)
    if own:
        return quantity, own, None
    ratio = unit_ratio(unit, stock, extra)
    if ratio is None:
        return None, stock, f"'{unit}' không đổi được sang {stock}"
    common = next((u for u in _APP_UNITS if unit_ratio(unit, u) == 1), None)
    return (quantity, common, None) if common else (quantity * ratio, stock, None)


class BomDraftService:
    def __init__(self, db: Session):
        self.db = db

    def _fail(self, status: str, message: str, **extra: Any) -> Dict[str, Any]:
        return {"success": False, "status": status, "message": message, **extra}

    def prepare(self, user_id: int, dish: str, materials: List[Dict[str, Any]], batch: Any = None) -> Dict[str, Any]:
        """
        materials: [{"product", "quantity", "unit"}]; batch: số món làm được từ lượng đã nói
        ("10 ly trà sữa hết 200 g trà" -> 10), lượng được chia về 1 món.
        """
        if get_user_business_type(self.db, user_id) == "SERVICE":
            return self._fail("not_supported", "Cửa hàng dịch vụ không quản lý kho nên không khai định mức nguyên liệu.")

        products = (
            self.db.query(Product)
            .filter(Product.user_id == user_id, Product.is_active.is_(True))
            .order_by(Product.product_name)
            .all()
        )
        by_type = lambda kind: [p for p in products if normalize_product_type(p.product_type) == kind]  # noqa: E731

        found = _match(dish, by_type(FINISHED))
        if len(found) > 1:
            names = [p.product_name for p in found[:MAX_CANDIDATES]]
            return self._fail("ambiguous_product", f"Có nhiều món gần giống '{dish}': {', '.join(names)}. "
                              "Bạn nói lại đúng tên món nhé.", candidates=names)
        if not found:
            other = next((p for p in products if normalize_name(p.product_name) == normalize_name(dish)), None)
            if other:
                kind = _TYPE_LABEL.get(normalize_product_type(other.product_type), "hàng bán lại")
                return self._fail("not_finished_good", f"'{other.product_name}' đang là {kind}, chỉ thành phẩm mới có định mức. "
                                  "Hãy đổi loại sản phẩm thành Thành phẩm rồi khai lại.")
            return self._fail("product_not_found", f"Món '{dish}' chưa có trong danh mục. "
                              f"Hãy thêm món trước (ví dụ: \"thêm món {dish} giá 25 nghìn\"), rồi khai định mức.",
                              product_name=dish)
        product = found[0]

        divisor = _positive(batch) or Decimal(1)
        raws = by_type(RAW)
        units = units_by_product(self.db, user_id, [p.product_id for p in raws])
        rows: Dict[int, Dict[str, Any]] = {}
        unmatched: List[Dict[str, Any]] = []
        for m in materials:
            name = str(m.get("product") or "").strip()
            hits = _match(name, raws)
            if len(hits) != 1:
                other = _match(name, products) if not hits else []
                same = next((p for p in other if normalize_name(p.product_name) == normalize_name(name)), None)
                unmatched.append({
                    "name": name,
                    "candidates": [p.product_name for p in hits[:MAX_CANDIDATES]],
                    "reason": (
                        "ambiguous" if hits else "wrong_type" if same else "not_found"
                    ),
                })
                continue
            raw = hits[0]
            quantity = _positive(m.get("quantity"))
            quantity = quantity / divisor if quantity is not None else None
            quantity, unit, note = _resolve_amount(quantity, m.get("unit"), raw.default_unit, units.get(raw.product_id))
            rows[raw.product_id] = {
                "material_product_id": raw.product_id,
                "material_name": raw.product_name,
                "stock_unit": raw.default_unit,
                "quantity": float(round(quantity, 4)) if quantity is not None else None,
                "unit": unit,
                "note": note,
            }

        if not rows:
            names = ", ".join(u["name"] for u in unmatched)
            hints = [f"'{u['name']}' có nhiều loại: {', '.join(u['candidates'])}" for u in unmatched if u["candidates"]]
            return self._fail(
                "material_not_found",
                f"{'. '.join(hints)}. Bạn nói rõ tên nguyên liệu nhé." if hints
                else f"Kho chưa có nguyên liệu: {names}. Hãy thêm các nguyên liệu này trước rồi khai định mức.",
                unmatched=unmatched,
            )

        return {
            "success": True,
            "status": "bom_draft",
            "payload": {
                "product_id": product.product_id,
                "product_name": product.product_name,
                "unit": product.default_unit,
                "unit_price": float(product.unit_price) if product.unit_price is not None else None,
                "batch": float(divisor),
                "materials": list(rows.values()),
                "unmatched": unmatched,
            },
            "message": f"Xem lại nguyên liệu cho 1 {product.default_unit or 'phần'} {product.product_name} rồi bấm Lưu định mức.",
        }
