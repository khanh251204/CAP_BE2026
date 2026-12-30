"""
Quy tắc bán hàng theo business_type & product_type (xem AGENTS.md mục 3).

Dùng chung cho bước tạo bản nháp (ban_hang handler) và bước xác nhận (InventoryService.sell_goods)
để hai nơi không bao giờ lệch nhau.
"""
import re
from typing import Any, Optional

from sqlalchemy.orm import Session


# Chính sách tồn kho khi bán
STRICT = "STRICT"                        # Bắt buộc đủ tồn kho, trừ kho OUT
MADE_TO_ORDER = "MADE_TO_ORDER"          # Cho phép bán khi thiếu kho, chỉ trừ phần đang có (không âm kho)
NO_INVENTORY = "NO_INVENTORY"            # Dịch vụ: không kiểm tra, không tạo OUT
RAW_MATERIAL_BLOCKED = "RAW_MATERIAL_BLOCKED"  # Nguyên liệu: không được bán trực tiếp

ERROR_INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
ERROR_CANNOT_SELL_RAW_MATERIAL = "cannot_sell_raw_material"

DEFAULT_BUSINESS_TYPE = "RESELLER"
DEFAULT_PRODUCT_TYPE = "RESALE"


def normalize_business_type(value: Optional[str]) -> str:
    v = str(value or "").strip().upper()
    return v if v in ("RESELLER", "PRODUCER", "SERVICE") else DEFAULT_BUSINESS_TYPE


def normalize_product_type(value: Optional[str]) -> str:
    v = str(getattr(value, "value", value) or "").strip().upper()
    return v if v in ("RESALE", "RAW_MATERIAL", "FINISHED_GOOD") else DEFAULT_PRODUCT_TYPE


def get_sale_stock_policy(business_type: Optional[str], product_type: Optional[str]) -> str:
    bt = normalize_business_type(business_type)
    pt = normalize_product_type(product_type)

    if bt == "SERVICE":
        return NO_INVENTORY
    # PRODUCER và RESELLER cùng luật: thành phẩm làm theo đơn (phải có định mức nguyên liệu nếu thiếu tồn kho),
    # nguyên liệu không bán trực tiếp, hàng bán lại phải đủ tồn kho.
    if pt == "RAW_MATERIAL":
        return RAW_MATERIAL_BLOCKED
    if pt == "FINISHED_GOOD":
        return MADE_TO_ORDER
    return STRICT


def get_user_business_type(db: Session, user_id: int) -> str:
    from app.models.user_model import User

    row = db.query(User.business_type).filter(User.user_id == user_id).first()
    return normalize_business_type(row[0] if row else None)


# "chưa trả", "ghi nợ", "còn nợ"... -> chưa thanh toán. So khớp theo từ, không theo chuỗi con
# để tránh các trường hợp như "KHÔNG NỢ" hay chuỗi bất kỳ có chứa "NO".
_PAID_PATTERN = re.compile(
    r"\b(không nợ|khong no|đã trả|da tra|đã thanh toán|da thanh toan|paid)\b",
    re.IGNORECASE,
)
_UNPAID_PATTERN = re.compile(
    r"\b(chưa trả|chua tra|chưa thanh toán|chua thanh toan|ghi nợ|ghi no|còn nợ|con no|nợ|"
    r"bán chịu|ban chiu|mua chịu|mua chiu|lấy chịu|lay chiu|chịu|ghi sổ|ghi so|"
    r"thiếu lại|thieu lai|còn thiếu|con thieu|thiếu|trả sau|tra sau|để sau trả|de sau tra|"
    r"pending|unpaid|credit)\b",
    re.IGNORECASE,
)


def is_unpaid_payment(raw_payment: Optional[str]) -> bool:
    text = str(raw_payment or "").strip()
    if not text:
        return False
    if _PAID_PATTERN.search(text):
        return False
    return bool(_UNPAID_PATTERN.search(text))


# =========================================================
# ĐƠN VỊ TÍNH KHI BÁN
# =========================================================
ERROR_INVALID_UNIT = "INVALID_UNIT"


def _normalize_unit(value: Optional[str]) -> str:
    import unicodedata

    text = unicodedata.normalize("NFC", str(value or "")).strip().lower()
    return re.sub(r"\s+", " ", text)


def _strip_accents(text: str) -> str:
    import unicodedata

    text = text.replace("đ", "d")
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def is_unit_valid(requested_unit: Optional[str], product_unit: Optional[str]) -> bool:
    """
    Đơn vị người dùng nói phải khớp đơn vị tính của sản phẩm (Product.default_unit).
    Không nói đơn vị, hoặc sản phẩm chưa khai báo đơn vị -> hợp lệ (dùng mặc định).
    So khớp không phân biệt hoa/thường và dấu ("Lon" == "lon", "hop" == "hộp").
    """
    req = _normalize_unit(requested_unit)
    prod = _normalize_unit(product_unit)
    if not req or not prod:
        return True
    return req == prod or _strip_accents(req) == _strip_accents(prod)


# Quy đổi đơn vị cùng loại (khối lượng về gram, thể tích về ml, chiều dài về mm). Khóa đã bỏ dấu, viết thường.
_UNIT_FACTORS = {
    "mass": {
        "g": 1, "gr": 1, "gam": 1, "gram": 1,
        "lang": 100,
        "kg": 1000, "kilogram": 1000, "kilo": 1000, "ki lo": 1000, "ky": 1000, "ki": 1000, "can": 1000,
        "yen": 10_000, "ta": 100_000, "tan": 1_000_000,
    },
    "volume": {
        "ml": 1, "mililit": 1, "mi li lit": 1, "cc": 1,
        "l": 1000, "lit": 1000, "liter": 1000, "litre": 1000,
    },
    "length": {
        "mm": 1, "milimet": 1, "mi li met": 1,
        "cm": 10, "centimet": 10, "xang ti met": 10, "phan": 10,
        "dm": 100, "tac": 100,
        "m": 1000, "met": 1000, "meter": 1000, "metre": 1000,
        "km": 1_000_000,
    },
}


def unit_key(value: Optional[str]) -> str:
    """Khóa so khớp đơn vị: viết thường, bỏ dấu, gộp khoảng trắng ("Gói" == "goi")."""
    return _strip_accents(_normalize_unit(value))


def unit_ratio(requested_unit: Optional[str], product_unit: Optional[str], extra_units: Optional[list] = None):
    """
    Số đơn vị sản phẩm trong 1 đơn vị người dùng nói (vd. kg -> g = 1000, g -> kg = 0.001).
    extra_units: đơn vị quy đổi riêng của sản phẩm [{"unit_name": "gói", "factor": 1000}]
    (1 gói = 1000 default_unit), được ưu tiên trước bảng đo lường chung.
    Trả None nếu hai đơn vị không quy đổi được cho nhau.
    """
    from decimal import Decimal

    req = unit_key(requested_unit)
    prod = unit_key(product_unit)
    if not req or not prod:
        return None
    for u in extra_units or []:
        if unit_key(u.get("unit_name")) == req:
            return Decimal(str(u.get("factor")))
    for table in _UNIT_FACTORS.values():
        if req in table and prod in table:
            return Decimal(table[req]) / Decimal(table[prod])
    return None


def unit_catalog_price(requested_unit: Optional[str], extra_units: Optional[list] = None):
    """
    Giá bán riêng đã khai báo cho 1 đơn vị quy đổi (vd 1 thùng = 210000đ rẻ hơn 24 lon).
    Trả None nếu không khai báo giá riêng (sẽ tự nhân theo giá lẻ).
    """
    from decimal import Decimal, InvalidOperation

    req = unit_key(requested_unit)
    if not req:
        return None
    for u in extra_units or []:
        if unit_key(u.get("unit_name")) == req:
            raw = u.get("unit_price")
            if raw in (None, ""):
                return None
            try:
                val = Decimal(str(raw))
                return val if val > 0 else None
            except (InvalidOperation, ValueError, TypeError):
                return None
    return None


def to_product_unit(entities: dict, product_unit: Optional[str], extra_units: Optional[list] = None) -> Optional[dict]:
    """
    Đưa số lượng / đơn giá người dùng nói về đơn vị tính của sản phẩm.
    - Đơn vị khớp (hoặc không nói / sản phẩm chưa có đơn vị) -> trả nguyên entities.
    - Quy đổi được ("nhập 5 kg thịt bò" với sản phẩm tính theo g) -> quantity 5000, unit "g", đơn giá chia 1000.
      total_price giữ nguyên (tổng tiền không đổi theo đơn vị).
    - extra_units: đơn vị quy đổi riêng của sản phẩm ("nhập 3 gói mì chính" với 1 gói = 1000 g -> 3000 g).
    - Không quy đổi được -> None (người gọi báo lỗi INVALID_UNIT như cũ).
    """
    from decimal import Decimal, InvalidOperation

    requested = entities.get("unit")
    if is_unit_valid(requested, product_unit):
        return entities
    ratio = unit_ratio(requested, product_unit, extra_units)
    if ratio is None:
        return None

    converted = {**entities, "unit": product_unit}
    try:
        if entities.get("quantity") not in (None, ""):
            converted["quantity"] = float(Decimal(str(entities["quantity"])) * ratio)
        for key in ("price", "unit_price"):
            if entities.get(key) not in (None, ""):
                converted[key] = float(Decimal(str(entities[key])) / ratio)
    except (InvalidOperation, ValueError, TypeError):
        return None
    return converted


def invalid_unit_message(
    product_name: str,
    requested_unit: str,
    product_unit: str,
    extra_units: Optional[list] = None,
) -> str:
    extra_names = [
        str(u.get("unit_name")).strip()
        for u in (extra_units or [])
        if isinstance(u, dict) and str(u.get("unit_name") or "").strip()
    ]
    if extra_names:
        allowed = ", ".join([f"'{product_unit}'"] + [f"'{n}'" for n in extra_names])
        return (
            f"Đơn vị '{requested_unit}' không tồn tại cho sản phẩm '{product_name}'. "
            f"Sản phẩm này hỗ trợ các đơn vị: {allowed}. Vui lòng nói lại số lượng theo đơn vị hợp lệ."
        )
    return (
        f"Đơn vị '{requested_unit}' không tồn tại cho sản phẩm '{product_name}'. "
        f"Sản phẩm này được tính theo '{product_unit}', vui lòng nói lại số lượng theo '{product_unit}'."
    )


# =========================================================
# BÁN NỢ (CREDIT SALE)
# =========================================================
_CUSTOMER_DEBT_INTENTS = ("khach_ghi_no", "ghi_no_khach_hang")


# Cụm từ chắc chắn là CHƯA TRẢ TIỀN: câu có cụm này thì là ghi nợ, kể cả khi LLM ghi "tiền mặt".
# (Không gồm "nợ" / "thiếu" đứng riêng: "bán 5 lon, thiếu 1 lon" không phải ghi nợ.)
_STRONG_UNPAID = re.compile(
    r"(chưa trả|chua tra|chưa thanh toán|chua thanh toan|chưa đưa tiền|chua dua tien|"
    r"ghi nợ|ghi no|bán nợ|ban no|mua nợ|mua no|nhập nợ|nhap no|lấy nợ|lay no|còn nợ|con no|"
    r"bán chịu|ban chiu|mua chịu|mua chiu|lấy chịu|lay chiu|nhập chịu|nhap chiu|ghi sổ|ghi so|"
    r"trả sau|tra sau|để sau trả|de sau tra)",
    re.IGNORECASE,
)


def resolve_payment(payment: Optional[str], text: Optional[str]) -> Optional[str]:
    """
    Trạng thái thanh toán của bán / nhập hàng:
    - Câu gốc có cụm chưa trả tiền ("chưa trả tiền", "ghi nợ", "bán chịu", "trả sau"...) -> "PENDING".
    - LLM ghi payment là chữ chưa trả ("chưa trả tiền", "nợ") -> chuẩn hóa thành "PENDING".
    - LLM bỏ trống payment, câu có ý chưa trả theo mẫu rộng ("bán chịu", "thiếu lại"...) -> "PENDING".
    - Còn lại giữ payment của LLM.
    """
    raw_text = str(text or "")
    if _STRONG_UNPAID.search(raw_text) and not _PAID_PATTERN.search(raw_text):
        return "PENDING"
    if is_unpaid_payment(payment):
        return "PENDING"
    if str(payment or "").strip():
        return payment
    return "PENDING" if is_unpaid_payment(raw_text) else payment


_SUPPLIER_ORG_CUE_RE = re.compile(
    r"(?<![\wÀ-ỹ])(?:nhà\s+cung\s+cấp|nhà\s+cung\s+cốc|ncc|đại\s+lý|lò\s+mổ|lò\s+thịt|lò\s+bánh|lò\s+bún|lò\s+chả|lò|"
    r"vựa|trại|mối\s+sỉ|mối|kho\s+sỉ|kho\s+hàng|nhà\s+vườn|xưởng\s+bao\s+bì|cửa\s+hàng\s+phụ\s+tùng|"
    r"điện\s+lực|cấp\s+nước|cho\s+nợ|nhập\s+nợ|mua\s+nợ|lấy\s+nợ|tiền\s+cọc|"
    r"công\s+ty|cơ\s+sở|xưởng|hãng|tổng\s+kho|kho\s+(?:gạo|bia|nước|vải|thuốc|lạnh)|"
    r"nhà\s+phân\s+phối|nhà\s+máy|hợp\s+tác\s+xã|chành)(?![\wÀ-ỹ])",
    re.IGNORECASE,
)

_SUPPLIER_REPAY_CUE_RE = re.compile(
    r"(?<![\wÀ-ỹ])(?:trả\s+nợ|trả\s+tiền\s+cho|thanh\s+toán\s+cho|thanh\s+toán\s+nợ|"
    r"(?:tôi|tui|em|mình)\s+(?:trả|thanh\s+toán))(?![\wÀ-ỹ])",
    re.IGNORECASE,
)

_UNPAID_DEFER_CUE_RE = re.compile(
    r"(?<![\wÀ-ỹ])(?:chưa\s+trả|trả\s+sau|trả\s+trước|đưa\s+trước|còn\s+lại|tuần\s+sau\s+trả|mai\s+trả)(?![\wÀ-ỹ])",
    re.IGNORECASE,
)

# Chủ quán là người trả: "gửi / chuyển cho <NCC> ... trả nợ" (không phải khách trả nợ)
_OWNER_PAYS_RE = re.compile(
    r"^\s*(?:(?:hôm\s+nay|hồi\s+sáng|sáng\s+nay|chiều\s+nay|tối\s+nay|ờ|à|thì|vừa|mới)\s+)*(?:gửi|chuyển|đưa)(?![\wÀ-ỹ])"
    r"|(?<![\wÀ-ỹ])(?:gửi|chuyển(?:\s+(?:khoản|bỏ|khoảng))?|đưa)\s+cho(?![\wÀ-ỹ])",
    re.IGNORECASE,
)

_CUSTOMER_REPAY_START_RE = re.compile(
    r"^\s*(?:thu\s+nợ|thu\s+lợ|thu\s+tiền\s+nợ)(?![\wÀ-ỹ])",
    re.IGNORECASE,
)

_SUBJECT_REPAY_RE = re.compile(
    r"^\s*(?!(?:trả|thanh\s+toán|tôi|tui|em|mình)\b)(.+?)\s+(?:trả\s+nợ|thanh\s+toán\s+nợ)(?![\wÀ-ỹ])",
    re.IGNORECASE,
)


_SUPPLIER_PAY_INTENTS = ("tra_no_nha_cung_cap", "tra_no_ncc", "thu_no_nha_cung_cap")
_NOT_EXPENSE_RE = re.compile(
    r"(?<!\w)(?:nợ|thiếu|tất toán|nhà cung cấp|ncc|đại lý|công ty|xưởng|lò|vựa|mối|tiền hàng|tiền cọc)(?!\w)", re.IGNORECASE
)
# "đóng tiền chỗ bán", "trả 90000 đồng tiền bốc xếp". Chỉ nhận khoản chi vận hành quen thuộc: "trả tiền gạo" có thể
# là trả tiền hàng nên vẫn hỏi nhà cung cấp; "nước" phải hết cụm để không lẫn "nước mía", "nước mắm".
_OPERATING_COST_RE = re.compile(
    r"(?<!\w)(?:đóng|trả|chi|nộp|thanh toán)\s+(?:[\d.,]+\s*(?:đồng|nghìn|ngàn|triệu|k|tr)?\s+)?"
    r"((?:(?:tiền|phí|cước|thuế)\s+)?(?:"
    r"chỗ(?=\s+(?:bán|ngồi|đậu|để|thuê)(?!\w)|\s*[\d,.]|\s*$)|thuê|sạp|quầy|ki\s?ốt|kiot|mặt bằng|vỉa hè|lề đường|chợ|bến bãi|"
    r"gửi xe|giữ xe|điện|nước(?=\s*(?:[\d,.]|$|tháng|máy|sinh hoạt))|rác|vệ sinh|internet|mạng|wifi|lương|nhân công|"
    r"bốc xếp|bốc vác|vận chuyển|ship|xăng|môn bài|bảo vệ|quảng cáo|sửa"
    r")(?!\w)[^\d,.]*)",
    re.IGNORECASE,
)
_COST_TAIL_RE = re.compile(
    r"\s+(?:hết|bằng|tiền mặt|chuyển khoản|hôm|sáng|trưa|chiều|tối|cho|là|tháng|rồi)(?!\w).*$", re.IGNORECASE
)


def resolve_operating_cost_intent(intent: Optional[str], entities: dict, text: Optional[str]) -> tuple:
    """
    LLM đôi khi coi "Đóng tiền chỗ bán 100 nghìn" là trả nợ nhà cung cấp rồi hỏi tên nhà cung cấp.
    Câu nêu rõ khoản chi vận hành, không có "nợ" và không nêu nhà cung cấp -> chi_phi.
    """
    if intent not in _SUPPLIER_PAY_INTENTS or not text:
        return intent, entities
    if any(entities.get(k) for k in ("supplier", "supplier_name", "supplier_id", "customer", "debt_id")):
        return intent, entities
    found = None if _NOT_EXPENSE_RE.search(text) else _OPERATING_COST_RE.search(text)
    if not found:
        return intent, entities
    spoken = _COST_TAIL_RE.sub("", " ".join(found.group(1).split())).strip()
    return "chi_phi", {**entities, "category": entities.get("category") or spoken}


def resolve_credit_sale_intent(intent: Optional[str], entities: dict, text: Optional[str] = None) -> tuple:
    """
    Chuẩn hóa chiều công nợ và đơn bán/mua chịu kèm hàng:
    1. Phân định ghi_no_nha_cung_cap vs tra_no_nha_cung_cap vs khach_ghi_no, và tra_no_nha_cung_cap vs thu_no_khach
       dựa trên dấu hiệu ngôn ngữ rõ ràng trong câu gốc (nếu có truyền `text`).
    2. "Ghi nợ chị Lan 5 thùng bia" là bán hàng chưa thu tiền: phải đi qua ban_hang để có
       Transaction_Detail + xuất kho OUT + Debt trong cùng một transaction.
    """
    raw_t = (text or "").strip()
    if raw_t:
        if intent in ("ban_hang", "chi_phi", "chi_tien") and re.search(
            r"(?:^\s*(?:nhập\s+kho|nhập|mua\s+hàng|mua\s+thêm)|,\s*nhập)\s+(?!nợ\b)",
            raw_t,
            re.IGNORECASE,
        ) and not re.match(r"^\s*bán\b", raw_t, re.IGNORECASE):
            if entities.get("customer") and not entities.get("supplier"):
                entities = {**entities, "supplier": entities.get("customer"), "customer": None}
            intent = "mua_hang"
        elif intent in ("chi_phi", "chi_tien") and re.match(
            r"^\s*khách\s+(?:chuyển\s+khoản|quét\s+mã|trả\s+tiền|thanh\s+toán|mua)\b",
            raw_t,
            re.IGNORECASE,
        ):
            intent = "ban_hang"
        elif intent in ("thu_no_khach", "thu_no_khach_hang") and re.search(
            r"(?<![\wÀ-ỹ])(?:còn\s+nợ|ghi\s+nợ|ghi\s+sổ|thiếu\s+lại)(?![\wÀ-ỹ])",
            raw_t,
            re.IGNORECASE,
        ) and not re.search(
            r"(?<![\wÀ-ỹ])(?:trả\s+nợ|thu\s+nợ|thanh\s+toán\s+nợ|gửi\s+lại)(?![\wÀ-ỹ])",
            raw_t,
            re.IGNORECASE,
        ):
            intent = "khach_ghi_no"

        if intent in ("ghi_no_nha_cung_cap", "ghi_no_ncc", "ncc_ghi_no"):
            if (
                _SUPPLIER_REPAY_CUE_RE.search(raw_t)
                and not _UNPAID_DEFER_CUE_RE.search(raw_t)
                and not _CUSTOMER_REPAY_START_RE.search(raw_t)
                and (
                    _SUPPLIER_ORG_CUE_RE.search(raw_t)
                    or re.match(r"^\s*(?:trả\s+nợ\s+cho|(?:tôi|tui|em|mình)\s+(?:trả|thanh\s+toán))", raw_t, re.IGNORECASE)
                )
            ):
                intent = "tra_no_nha_cung_cap"
            elif not _SUPPLIER_ORG_CUE_RE.search(raw_t) and re.search(
                r"(?<![\wÀ-ỹ])(?:ghi\s+nợ|ghi\s+sổ|còn\s+nợ|khách)(?![\wÀ-ỹ])", raw_t, re.IGNORECASE
            ):
                if entities.get("supplier") and not entities.get("customer"):
                    entities = {**entities, "customer": entities.get("supplier"), "supplier": None}
                intent = "khach_ghi_no"
        elif intent in ("tra_no_nha_cung_cap", "tra_no_ncc"):
            if not _SUPPLIER_ORG_CUE_RE.search(raw_t) and (
                _CUSTOMER_REPAY_START_RE.search(raw_t)
                or (_SUBJECT_REPAY_RE.search(raw_t) and not _OWNER_PAYS_RE.search(raw_t))
            ):
                if entities.get("supplier") and not entities.get("customer"):
                    entities = {**entities, "customer": entities.get("supplier"), "supplier": None}
                intent = "thu_no_khach"

    has_items = isinstance(entities.get("items"), list) and len(entities["items"]) > 0
    if intent in _CUSTOMER_DEBT_INTENTS and ((entities.get("product") and entities.get("quantity")) or has_items):
        payment = entities.get("payment")
        return "ban_hang", {**entities, "payment": payment if is_unpaid_payment(payment) else "PENDING"}
    if intent in ("ghi_no_nha_cung_cap", "ghi_no_ncc", "ncc_ghi_no") and ((entities.get("product") and entities.get("quantity")) or has_items):
        payment = entities.get("payment")
        return "mua_hang", {**entities, "payment": payment if is_unpaid_payment(payment) else "PENDING"}
    return intent, entities



# =========================================================
# TỔNG TIỀN -> ĐƠN GIÁ ("bán 5 lon hết 100k")
# =========================================================
_GOODS_INTENTS = ("ban_hang", "mua_hang", "nhap_hang")


def order_total(total_price: Any, unit_price: Any, quantity: Any) -> Optional[float]:
    """
    Tổng tiền đơn hàng: người dùng nói tổng ("2 lốc 50k") thì giữ đúng số đó
    (tránh 3 x 16.666,67 = 50.000,01); không thì = số lượng x đơn giá (Decimal).
    """
    from decimal import Decimal, InvalidOperation

    try:
        if total_price not in (None, ""):
            return float(Decimal(str(total_price)))
        if unit_price in (None, "") or quantity in (None, ""):
            return None
        return float(Decimal(str(unit_price)) * Decimal(str(quantity)))
    except (InvalidOperation, ValueError, TypeError):
        return None


_PER_UNIT_PRICE_RE = re.compile(
    r"(?:"
    r"(?:\bđồng\b|\bk\b|\bngàn\b|\bnghìn\b|\btriệu\b|\btrăm\b|\bcủ\b|\bxị\b|\bcành\b)\s*"
    r"(?:mỗi|từng|1|một|/|trên)\s*"
    r"(?:kg|ký|kí|cân|lạng|g|gam|gram|lít|lit|l|ml|tạ|tấn|"
    r"bao|thùng|hộp|gói|chai|lon|ly|cốc|chén|ổ|bó|quả|trái|củ|con|cái|"
    r"tô|bát|dĩa|đĩa|phần|suất|túi|bịch|vỉ|lốc|hũ|viên|cuốn|cặp|đôi|bộ|mét|m|khay|két|giỏ|đọi|hột|xâu|bọc|can|xấp|cây|chục|đơn\s*vị)\b"
    r"|/\s*(?:kg|ký|kí|cân|lạng|g|gam|gram|lít|lit|l|ml|tạ|tấn|"
    r"bao|thùng|hộp|gói|chai|lon|ly|cốc|chén|ổ|bó|quả|trái|củ|con|cái|"
    r"tô|bát|dĩa|đĩa|phần|suất|túi|bịch|vỉ|lốc|hũ|viên|cuốn|cặp|đôi|bộ|mét|m|khay|két|giỏ|đọi|hột|xâu|bọc|can|xấp|cây)\b"
    r"|\b(?:mỗi|từng)\s+(?:kg|ký|kí|cân|lạng|bao|thùng|hộp|gói|chai|lon|ly|cốc|ổ|bó|quả|trái|con|cái|tô|bát|dĩa|đĩa|phần|suất|vỉ|lốc|khay|két|giỏ|đọi|hột|xâu|bọc|can|xấp|cây)\b"
    r"|\b(?:đơn\s+giá|giá\s+lẻ)\b"
    r")",
    re.IGNORECASE,
)


def resolve_total_price(intent: Optional[str], entities: dict, text: Optional[str] = None) -> dict:
    """
    Phân biệt đơn giá (price) vs tổng tiền (total_price) và tự chia bằng Decimal khi cần:
    - Nếu câu có dấu hiệu đơn giá ("5k mỗi kí", "30k/kg", "25000 đồng một ly") -> giữ nguyên price, KHÔNG chia.
    - Nếu câu KHÔNG có dấu hiệu đơn giá và có quantity != 1 ("Nhập 300 kg thịt heo giá 1.5 triệu")
      -> hiểu số tiền là total_price, tự chia: price = total_price / quantity.
    - Nghiệp vụ chỉ có tiền (chi_phi, thu/trả nợ...): chưa có price -> price = total_price.
    - khach_ghi_no tự xử lý total_price trong handler, giữ nguyên.
    """
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    if intent in ("khach_ghi_no", "ghi_no_khach_hang"):
        return entities

    has_goods = bool(entities.get("product")) and entities.get("quantity") not in (None, "")
    if text and text.strip() and (intent in _GOODS_INTENTS or has_goods):
        is_per_unit = bool(_PER_UNIT_PRICE_RE.search(text))
        if is_per_unit:
            # Có "mỗi kí" / "một cái" / "/kg": nếu LLM nhầm đưa vào total_price thì chuyển về price (không chia)
            if entities.get("price") in (None, "") and entities.get("total_price") not in (None, ""):
                return {**entities, "price": entities.get("total_price"), "total_price": None}
            return entities
        else:
            # Không có chỉ dẫn đơn giá: chỉ chuyển price -> total_price khi:
            # 1) price khớp đúng con số xuất hiện trong câu nói (không chia đôi lần 2 nếu LLM đã tự chia ra đơn giá,
            #    và không chia nhầm đơn giá lấy từ catalog), VÀ
            # 2) kết quả chia là số tiền VND hợp lệ (>= 500đ và chia chẵn), tránh chia sai kiểu "95 kg giá 115k".
            if entities.get("total_price") in (None, "") and entities.get("price") not in (None, ""):
                try:
                    qty_chk = Decimal(str(entities.get("quantity")))
                    price_chk = Decimal(str(entities.get("price")))
                    if qty_chk > 0 and qty_chk != Decimal("1") and price_chk > 0:
                        spoken_nums: list[Decimal] = []
                        for m_grp in re.finditer(r"(?<![\d.,])\d{1,3}(?:[.,]\d{3})+(?![\d.,])", text):
                            spoken_nums.append(Decimal(re.sub(r"[.,]", "", m_grp.group(0))))
                        for m_num in re.finditer(r"(?<![\d])(\d+(?:\.\d+)?)(?![\d])", text):
                            spoken_nums.append(Decimal(m_num.group(1)))
                        expected_total = price_chk * qty_chk
                        price_spoken = any(abs(n - price_chk) < Decimal("1") for n in spoken_nums)
                        total_already_spoken = any(abs(n - expected_total) < Decimal("1") for n in spoken_nums)
                        unit_cand = price_chk / qty_chk
                        clean_unit = unit_cand >= Decimal("500") and (
                            price_chk % qty_chk == 0 or (price_chk * 2) % qty_chk == 0
                        )
                        if price_spoken and not total_already_spoken and clean_unit:
                            entities = {**entities, "total_price": entities.get("price"), "price": None}
                except (InvalidOperation, ValueError, TypeError):
                    pass

    total = entities.get("total_price")
    if total in (None, "") or entities.get("price") not in (None, ""):
        return entities

    try:
        total_dec = Decimal(str(total))
    except (InvalidOperation, ValueError):
        return entities

    # Có hàng + số lượng (kể cả ghi nợ NCC "ghi nợ NCC A 2 lốc sữa chua 50k") -> total là tiền cả đơn
    if intent in _GOODS_INTENTS or has_goods:
        try:
            qty_dec = Decimal(str(entities.get("quantity")))
        except (InvalidOperation, ValueError, TypeError):
            return entities  # chưa có số lượng: validator sẽ hỏi, giữ total_price cho lượt sau
        if qty_dec <= 0:
            return entities
        price = (total_dec / qty_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return {**entities, "price": float(price)}

    return {**entities, "price": float(total_dec)}

# =========================================================
# TRẢ TRƯỚC MỘT PHẦN ("mới trả 20k", "đưa trước 200k còn lại ghi nợ", "trả một nửa")
# =========================================================
# LLM nhận ra payment = "PARTIAL" nhưng không trả số tiền đã trả -> đơn bị ghi là trả đủ, không có nợ.
# Đọc số tiền / tỉ lệ đã trả từ câu gốc (đã chuẩn hóa tiền: "20k" -> "20000 đồng").
_PAY_VERB = (
    r"(?:trả|tra|đưa|dua|thanh toán|thanh toan|gửi|gui|chuyển khoản|chuyen khoan|chuyển|chuyen|"
    r"đặt cọc|dat coc|cọc|coc)"
)
# Từ đệm giữa động từ và số tiền: "đưa trước", "trả được", "trả cho tôi", "chuyển khoản trước"...
_PAY_FILLER = (
    r"(?:\s+(?:trước|truoc|được|duoc|có|co|mới|moi|rồi|roi|tiền|tien|khoảng|khoang|là|la|"
    r"cho\s+(?:tôi|toi|tui|em|mình|minh|anh|chị|chi|cô|co|chú|chu)))*"
)
_PAID_MONEY = re.compile(
    r"(?<!\w)" + _PAY_VERB + _PAY_FILLER
    + r"\s+(\d[\d.,]*)\s*(k|nghìn|nghin|ngàn|ngan|triệu|trieu|tr|đồng|dong|đ|vnđ|vnd)?(?![\w/%])",
    re.IGNORECASE,
)
_PAID_HALF = re.compile(r"(?<!\w)" + _PAY_VERB + _PAY_FILLER + r"\s+(?:(?:một|mot|1)\s+)?(?:nửa|nua)(?!\w)", re.IGNORECASE)
_PAID_FRACTION = re.compile(r"(?<!\w)" + _PAY_VERB + _PAY_FILLER + r"\s+1\s*/\s*([2-9])(?![\d.,])", re.IGNORECASE)
_PAID_PERCENT = re.compile(r"(?<!\w)" + _PAY_VERB + _PAY_FILLER + r"\s+(\d{1,3})\s*(?:%|phần trăm|phan tram)", re.IGNORECASE)
_MONEY_SCALE = {"k": 1000, "nghìn": 1000, "nghin": 1000, "ngàn": 1000, "ngan": 1000,
                "triệu": 1_000_000, "trieu": 1_000_000, "tr": 1_000_000}


def _money_value(raw: str, suffix: Optional[str]) -> Optional[float]:
    raw = raw.rstrip(".,")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        raw = re.sub(r"[.,]", "", raw)  # 50.000 / 1,200,000 là phân cách hàng nghìn
    try:
        value = float(raw.replace(",", "."))
    except ValueError:
        return None
    scale = _MONEY_SCALE.get(str(suffix or "").lower())
    if scale:
        return value * scale
    # Không có chữ tiền: số nhỏ là số lượng hàng ("đưa 2 thùng"), không phải tiền
    return value if suffix or value >= 1000 else None


def resolve_amount_paid(intent: Optional[str], entities: dict, text: Optional[str]) -> dict:
    """
    Bán / mua / nhập hàng có trả trước một phần:
    - "mới trả 20000 đồng", "đưa trước 200k" -> amount_paid = số tiền đó.
    - "trả một nửa", "trả 1/2", "trả trước 30%" -> amount_paid_ratio (handler nhân với tổng tiền đơn,
      vì đơn giá có thể lấy từ danh mục, ở bước này chưa biết tổng).
    Đã có amount_paid thì giữ nguyên.
    """
    if intent not in _GOODS_INTENTS or not isinstance(entities, dict):
        return entities
    if entities.get("amount_paid") not in (None, ""):
        return entities
    raw = str(text or "")
    for m in _PAID_MONEY.finditer(raw):
        value = _money_value(m.group(1), m.group(2))
        if value is not None and value > 0:
            return {**entities, "amount_paid": value}
    ratio = None
    if _PAID_HALF.search(raw):
        ratio = 0.5
    elif (m := _PAID_FRACTION.search(raw)):
        ratio = 1 / int(m.group(1))
    elif (m := _PAID_PERCENT.search(raw)) and 0 < int(m.group(1)) <= 100:
        ratio = int(m.group(1)) / 100
    return {**entities, "amount_paid_ratio": ratio} if ratio else entities


def resolve_order_paid(entities: dict, total_amount: Optional[float]) -> Optional[float]:
    """
    Số tiền đã trả của đơn (None = không nói): amount_paid, hoặc tỉ lệ x tổng tiền.
    Không vượt tổng tiền ("đưa 100k" cho đơn 84k là khách đưa dư, không phải trả 100k).
    """
    paid: Any = entities.get("amount_paid")
    if paid in (None, ""):
        ratio = entities.get("amount_paid_ratio")
        if ratio in (None, "") or total_amount is None:
            return None
        try:
            paid = round(float(total_amount) * float(ratio))
        except (TypeError, ValueError):
            return None
    try:
        paid = float(paid)
    except (TypeError, ValueError):
        paid = 0.0
    if total_amount is not None and paid > float(total_amount):
        paid = float(total_amount)
    return paid


def is_partial_payment(raw_payment: Optional[str]) -> bool:
    """LLM ghi "PARTIAL" / "trả một phần" nhưng không có số tiền đã trả -> phải hỏi lại."""
    text = str(raw_payment or "").strip().lower()
    return text in ("partial", "trả một phần", "tra mot phan", "một phần", "mot phan", "trả bớt", "tra bot")
