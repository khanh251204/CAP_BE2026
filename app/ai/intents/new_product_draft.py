"""
Bước bản nháp khi người dùng nhắc tới sản phẩm CHƯA CÓ trong danh mục.

Dùng chung cho ban_hang, mua_hang, nhap_hang, nhap_kho:
- Quyết định có được tạo sản phẩm mới không (theo luồng & loại hình kinh doanh, quyền product:create).
- Hỏi lại thông tin còn thiếu (giá, đơn vị) thay vì tạo sản phẩm thiếu dữ liệu.
- Trả về spec để handler đính kèm vào payload["new_product"]; sản phẩm chỉ thật sự được tạo khi xác nhận.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from app.services.new_product_service import (
    FLOW_PURCHASE,
    FLOW_SALE,
    FLOW_STOCK_IN,
    build_spec,
    can_create_on_flow,
    default_product_type,
)
from app.services.unit_conversion_service import SUGGESTION_KEY, suggest_conversion

PRICE_LABEL = {
    FLOW_PURCHASE: "giá nhập",
    FLOW_SALE: "giá bán",
    FLOW_STOCK_IN: "giá bán",
}

SERVICE_DEFAULT_UNIT = "lần"

# Cờ nội bộ do agent gắn khi nhập bằng giọng nói / câu chữ: nhập hàng sản phẩm MỚI phải có giá bán
ASK_SALE_PRICE_KEY = "_ask_sale_price"
SALE_PRICES_KEY = "sale_prices"


_SALE_PRICE_PHRASE = re.compile(r"[,;.\s]*giá\s+bán\s+(\d[\d.,]*)\s*(?:đồng|đ)\b[.,;\s]*", re.IGNORECASE)


def split_sale_price_phrases(text: str) -> Tuple[str, List[float]]:
    """
    Tách cụm "giá bán 150000 đồng" mà app ghép vào câu khi người dùng điền ô "Giá bán".
    Trả về (câu đã bỏ cụm, danh sách giá bán theo thứ tự). Bỏ cụm khỏi câu để LLM không nhầm với giá nhập.
    """
    prices: List[float] = []

    def _take(m: "re.Match[str]") -> str:
        digits = re.sub(r"[^0-9]", "", m.group(1))
        if digits:
            prices.append(float(digits))
        return " "

    cleaned = _SALE_PRICE_PHRASE.sub(_take, text or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;")
    return (cleaned if prices else (text or "")), prices


def split_import_sale_price(text: str) -> Tuple[str, List[float]]:
    """
    Câu NHẬP hàng có nói cả giá bán ("nhập 30 kg nho giá 30000 đồng giá bán 50000 đồng"): tách giá bán ra.
    Câu bán hàng / thêm sản phẩm / sửa giá thì giữ nguyên, vì ở đó "giá bán" là giá chính.
    """
    rest, prices = split_sale_price_phrases(text)
    if prices and re.search(r"\b(?:nhập|mua)\b", rest, re.IGNORECASE) and not re.search(r"\bbán\b", rest, re.IGNORECASE):
        return rest, prices
    return text, []


_IMPORT_PRICE = re.compile(r"(?<!đơn )\bgiá(?:\s+nhập)?\s+(\d[\d.,]*)(?=\s*đồng\b)", re.IGNORECASE)


def mark_import_unit_price(text: str, sale_price: float) -> str:
    """
    Đã có giá bán của một đơn vị thì "giá (nhập) 30000 đồng" cũng là của một đơn vị: đổi thành "đơn giá 30000 đồng"
    để không bị hiểu là tổng tiền cả lô. Số lớn hơn giá bán thì giữ nguyên (nhiều khả năng là tổng tiền).
    """
    def _mark(m: "re.Match[str]") -> str:
        value = float(re.sub(r"[^0-9]", "", m.group(1)) or 0)
        return f"đơn giá {m.group(1)}" if 0 < value <= sale_price else m.group(0)

    return _IMPORT_PRICE.sub(_mark, text or "")


def _positive(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def user_units_hint(user_id: int) -> str:
    """Gợi ý đơn vị tính từ danh mục của user, vd: "lon, thùng, kg". Chưa có thì dùng ví dụ chung."""
    from app.configs.database import get_db_session
    from app.services.draft_lookup_service import DraftLookupService

    db = get_db_session()
    try:
        units = DraftLookupService.get_user_units(db, user_id)
    except Exception:
        units = []
    finally:
        db.close()
    return ", ".join(units) if units else "cái, kg, lon, ly..."


def prepare_new_product(
    flow: str,
    intent: str,
    user_id: int,
    product_name: str,
    entities: Dict[str, Any],
    business_type: Optional[str],
) -> Dict[str, Any]:
    """
    Trả về {"spec": {...}} nếu được tạo sản phẩm mới,
    hoặc {"response": {...}} là phản hồi trả thẳng cho người dùng (lỗi / hỏi thêm thông tin).
    """
    if not can_create_on_flow(flow, business_type):
        if str(business_type or "").strip().upper() == "PRODUCER":
            message = (
                f"Món '{product_name}' chưa có trong danh mục và chưa khai báo định mức nguyên liệu nên không thể bán. "
                f"Hãy thêm '{product_name}' vào danh mục (loại thành phẩm) và khai báo định mức nguyên liệu trước."
            )
        else:
            message = (
                f"Sản phẩm '{product_name}' chưa có trong danh mục và chưa từng nhập kho nên không thể bán. "
                f"Hãy nhập hàng '{product_name}' trước (ví dụ: \"nhập 10 {entities.get('unit') or 'cái'} {product_name} giá ...\")."
            )
        return {"response": {
            "success": False,
            "status": "product_not_found",
            "intent": intent,
            "product_name": product_name,
            "message": message,
        }}

    from app.services.permission_service import PermissionService
    if not PermissionService.has_permission(user_id, "product:create"):
        return {"response": {
            "success": False,
            "status": "product_not_found",
            "intent": intent,
            "product_name": product_name,
            "message": (
                f"Sản phẩm '{product_name}' chưa có trong danh mục và bạn không có quyền thêm sản phẩm mới. "
                "Hãy nhờ chủ cửa hàng thêm sản phẩm này trước."
            ),
        }}

    price = entities.get("price") if entities.get("price") is not None else entities.get("unit_price")
    unit = entities.get("unit")
    sale_price = entities.get("sale_price")
    # Nhập hàng (giọng nói): sản phẩm mới bán lại phải có giá bán; nguyên liệu (quán/xưởng) không bán trực tiếp nên bỏ qua
    need_sale_price = (
        flow == FLOW_PURCHASE
        and bool(entities.get(ASK_SALE_PRICE_KEY))
        and default_product_type(flow, business_type) != "RAW_MATERIAL"
    )
    is_service = str(business_type or "").strip().upper() == "SERVICE"
    if is_service and not unit:
        unit = SERVICE_DEFAULT_UNIT  # "Cắt tóc 80k": dịch vụ tính theo lần, không hỏi lại đơn vị
    missing = []
    # Nhập hàng / bán hàng cần giá để tính tiền; nhập kho đơn thuần thì giá bán có thể bổ sung sau
    if flow in (FLOW_PURCHASE, FLOW_SALE) and not _positive(price):
        missing.append("price")
    if need_sale_price and not _positive(sale_price):
        missing.append("sale_price")
    if not unit:
        missing.append("unit")
    if missing:
        asks = []
        if "price" in missing:
            asks.append(PRICE_LABEL[flow])
        if "sale_price" in missing:
            asks.append("giá bán")
        if "unit" in missing:
            asks.append(f"đơn vị tính (các đơn vị bạn đang dùng: {user_units_hint(user_id)})")
        return {"response": {
            "success": False,
            "status": "need_information",
            "intent": intent,
            "missing_fields": missing,
            "new_product": True,
            "product_name": product_name,
            "message": f"Sản phẩm '{product_name}' chưa có trong danh mục. Cho mình biết {' và '.join(asks)} để thêm sản phẩm mới.",
        }}

    spec = build_spec(
        product_name,
        unit,
        # Nhập hàng: giá người dùng nói là GIÁ NHẬP, không dùng làm giá bán của sản phẩm
        sale_price=(sale_price if need_sale_price else None) if flow == FLOW_PURCHASE else price,
        product_type=default_product_type(flow, business_type),
        price_from_item=(flow == FLOW_SALE),
    )
    if is_service:
        # product_type vẫn lưu RESALE (enum DB), chỉ đổi cách gọi trong câu xác nhận
        spec["label"] = "dịch vụ"
    elif flow in (FLOW_PURCHASE, FLOW_STOCK_IN):
        conversion = suggest_conversion(product_name, unit, spec["product_type"])
        if conversion:
            spec[SUGGESTION_KEY] = conversion  # app hỏi "1 gói bằng bao nhiêu?" ở màn Xác nhận
    return {"spec": spec}


def new_product_note(spec: Dict[str, Any]) -> str:
    """Câu ghi chú chèn vào câu hỏi xác nhận."""
    from app.services.new_product_service import describe
    if spec.get("label") == "dịch vụ":
        note = f" [Dịch vụ mới {describe(spec).replace('(dịch vụ, ', '(')} sẽ được thêm vào danh mục]"
    else:
        note = f" [Sản phẩm mới {describe(spec)} sẽ được thêm vào danh mục]"
    if spec.get("product_type") == "RAW_MATERIAL":
        note = note[:-1] + " — nguyên liệu, không bán trực tiếp]"
    return note
