import unicodedata
from typing import Optional, Dict, Any
from sqlalchemy import or_, and_, func


def build_region_sql_condition(column, region_filter: Optional[str]):
    """
    Tạo điều kiện lọc SQL cho cột User.region:
      - 'HUE': Chỉ lấy khu vực thuộc Huế ('Huế', 'Thừa Thiên Huế', 'TP Huế'...)
      - 'OTHER': Các tỉnh/thành phố khác ngoài Huế
      - 'UNKNOWN': Chưa có thông tin khu vực
      - Chuỗi bất kỳ khác: Tìm gần đúng theo tên tỉnh/thành phố
    """
    if not region_filter or not region_filter.strip():
        return None
    clean = region_filter.strip()
    upper = clean.upper()
    if upper == "ALL":
        return None

    hue_cond = or_(
        column.ilike("%huế%"),
        column.ilike("%Huế%"),
        func.lower(column).like("%hue%"),
    )
    if upper == "HUE":
        return and_(column.isnot(None), hue_cond)
    if upper == "OTHER":
        return and_(
            column.isnot(None),
            func.trim(column) != "",
            ~hue_cond,
        )
    if upper == "UNKNOWN":
        return or_(column.is_(None), func.trim(column) == "")
    # Tên tỉnh: khớp mọi cách viết / tên cũ của tỉnh đó (VD 'Thành phố Huế' khớp cả 'Huế', 'Thừa Thiên Huế')
    target = canonical_province(clean)
    conds = [column.ilike(f"%{name}%") for name in province_aliases(clean)]
    if target == "Thành phố Huế":
        conds.append(hue_cond)
    return and_(column.isnot(None), or_(*conds))


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "D")


# ---------------------------------------------------------------------------
# Chuẩn hoá tên tỉnh / thành phố (34 đơn vị sau sáp nhập 01/07/2025).
# User.region do app ghi nhiều kiểu ("Huế", "Thành phố Huế", "TP HCM", tên tỉnh cũ...) -> gộp về một tên để
# Admin đếm / lọc / hiển thị đúng một tỉnh. Chỉ đổi khi đọc, KHÔNG sửa dữ liệu trong DB.
# ---------------------------------------------------------------------------
_CITIES = {"Hà Nội", "Huế", "Hải Phòng", "Đà Nẵng", "Hồ Chí Minh", "Cần Thơ"}
_PROVINCES = [
    "Hà Nội", "Huế", "Hải Phòng", "Đà Nẵng", "Hồ Chí Minh", "Cần Thơ",
    "Lai Châu", "Điện Biên", "Sơn La", "Lạng Sơn", "Quảng Ninh", "Thanh Hóa", "Nghệ An", "Hà Tĩnh", "Cao Bằng",
    "Tuyên Quang", "Lào Cai", "Thái Nguyên", "Phú Thọ", "Bắc Ninh", "Hưng Yên", "Ninh Bình", "Quảng Trị",
    "Quảng Ngãi", "Gia Lai", "Khánh Hòa", "Lâm Đồng", "Đắk Lắk", "Đồng Nai", "Tây Ninh", "Vĩnh Long",
    "Đồng Tháp", "Cà Mau", "An Giang",
]
# Tên cũ / cách viết khác -> tỉnh mới
_ALIASES = {
    "Thừa Thiên Huế": "Huế", "TT Huế": "Huế",
    "HCM": "Hồ Chí Minh", "TPHCM": "Hồ Chí Minh", "Sài Gòn": "Hồ Chí Minh",
    "Bình Dương": "Hồ Chí Minh", "Bà Rịa Vũng Tàu": "Hồ Chí Minh", "Bà Rịa": "Hồ Chí Minh", "Vũng Tàu": "Hồ Chí Minh",
    "Quảng Nam": "Đà Nẵng",
    "Hà Giang": "Tuyên Quang", "Yên Bái": "Lào Cai", "Bắc Kạn": "Thái Nguyên", "Bắc Cạn": "Thái Nguyên",
    "Hòa Bình": "Phú Thọ", "Vĩnh Phúc": "Phú Thọ", "Bắc Giang": "Bắc Ninh", "Thái Bình": "Hưng Yên",
    "Hải Dương": "Hải Phòng", "Hà Nam": "Ninh Bình", "Nam Định": "Ninh Bình", "Quảng Bình": "Quảng Trị",
    "Kon Tum": "Quảng Ngãi", "Bình Định": "Gia Lai", "Ninh Thuận": "Khánh Hòa", "Đắk Nông": "Lâm Đồng",
    "Bình Thuận": "Lâm Đồng", "Phú Yên": "Đắk Lắk", "Bình Phước": "Đồng Nai", "Long An": "Tây Ninh",
    "Tiền Giang": "Đồng Tháp", "Bến Tre": "Vĩnh Long", "Trà Vinh": "Vĩnh Long", "Sóc Trăng": "Cần Thơ",
    "Hậu Giang": "Cần Thơ", "Bạc Liêu": "Cà Mau", "Kiên Giang": "An Giang",
    "Khánh Hoà": "Khánh Hòa", "Thanh Hoá": "Thanh Hóa", "Hoà Bình": "Phú Thọ", "Đăk Lăk": "Đắk Lắk", "Daklak": "Đắk Lắk",
}
_PREFIX_RE = ("thanh pho ", "tp. ", "tp ", "tinh ", "t. ")


def _fold_name(text: str) -> str:
    folded = _strip_accents(unicodedata.normalize("NFC", str(text))).lower()
    for ch in ".,-_/":
        folded = folded.replace(ch, " ")
    return " ".join(folded.split())


_FOLD_TO_PROVINCE: Dict[str, str] = {}
for _p in _PROVINCES:
    _FOLD_TO_PROVINCE[_fold_name(_p)] = _p
for _alias, _p in _ALIASES.items():
    _FOLD_TO_PROVINCE[_fold_name(_alias)] = _p
# Khoá dài khớp trước ("ba ria vung tau" trước "vung tau", "thua thien hue" trước "hue")
_FOLD_KEYS_LONGEST_FIRST = sorted(_FOLD_TO_PROVINCE, key=len, reverse=True)


def _display_name(province: str) -> str:
    return f"Thành phố {province}" if province in _CITIES else f"Tỉnh {province}"


def canonical_province(region: Optional[str]) -> Optional[str]:
    """
    Tên tỉnh chuẩn sau sáp nhập 2025, dạng app đang ghi: 'Thành phố Huế', 'Thành phố Hồ Chí Minh', 'Tỉnh Ninh Bình'.
    VD: 'Huế' / 'TP Huế' / 'Thừa Thiên Huế' -> 'Thành phố Huế'; 'TP HCM' -> 'Thành phố Hồ Chí Minh';
    'Quảng Nam' -> 'Thành phố Đà Nẵng'. Không nhận ra thì trả nguyên chuỗi (đã cắt khoảng trắng); rỗng -> None.
    """
    if not region or not str(region).strip():
        return None
    raw = " ".join(str(region).split())
    folded = _fold_name(raw)
    stripped = folded
    for pre in _PREFIX_RE:
        if stripped.startswith(pre):
            stripped = stripped[len(pre):]
            break
    if stripped in _FOLD_TO_PROVINCE:
        return _display_name(_FOLD_TO_PROVINCE[stripped])
    padded = f" {folded} "
    for key in _FOLD_KEYS_LONGEST_FIRST:
        if f" {key} " in padded:
            return _display_name(_FOLD_TO_PROVINCE[key])
    return raw


def province_aliases(province_filter: str) -> list:
    """Mọi cách viết có thể có trong DB của một tỉnh (dùng để lọc SQL theo tỉnh đã chuẩn hoá)."""
    target = canonical_province(province_filter)
    names = [p for p in _PROVINCES if _display_name(p) == target]
    if not names:
        return [province_filter.strip()]
    base = names[0]
    out = [base] + [a for a, p in _ALIASES.items() if p == base]
    if base == "Hồ Chí Minh":
        out.append("HCM")
    return out


def is_hue_region(region: Optional[str]) -> bool:
    """
    Kiểm tra chuỗi khu vực/tỉnh thành có thuộc Huế hay không
    (VD: 'Huế', 'TP Huế', 'Thành phố Huế', 'Thừa Thiên Huế', 'Thua Thien Hue'...).
    """
    if not region or not str(region).strip():
        return False
    folded = _strip_accents(str(region).strip()).lower()
    tokens = folded.replace(".", " ").replace(",", " ").replace("-", " ").split()
    return "hue" in tokens or "thua thien hue" in folded


def resolve_region_group(region: Optional[str]) -> Optional[str]:
    """
    Phân nhóm khu vực để phân biệt nhanh Huế vs Tỉnh khác:
      - 'HUE': Khu vực Huế
      - 'OTHER': Tỉnh / thành phố khác ngoài Huế
      - None: Chưa có thông tin khu vực
    """
    if not region or not str(region).strip():
        return None
    return "HUE" if is_hue_region(region) else "OTHER"


def resolve_region_group_label(region: Optional[str]) -> str:
    group = resolve_region_group(region)
    if group == "HUE":
        return "Huế"
    if group == "OTHER":
        return "Tỉnh khác"
    return "Chưa rõ"


def build_user_region_contact(user: Any, fallback_region: Optional[str] = None) -> Dict[str, Any]:
    """
    Trích xuất thông tin khu vực và liên hệ của người dùng (phục vụ Data Lake, Export & Admin).
    """
    raw_region = (
        (fallback_region.strip() if isinstance(fallback_region, str) and fallback_region.strip() else None)
        or (user.region.strip() if user and getattr(user, "region", None) and str(user.region).strip() else None)
    )
    raw_region = canonical_province(raw_region)
    group = resolve_region_group(raw_region)
    phone = getattr(user, "phone_number", None) if user else None
    email = getattr(user, "email", None) if user else None
    full_name = getattr(user, "full_name", None) if user else None
    store_name = getattr(user, "store_name", None) if user else None

    contact_parts = [p for p in (phone, email) if p and str(p).strip()]
    contact_str = " | ".join(str(p).strip() for p in contact_parts) if contact_parts else None

    return {
        "user_id": getattr(user, "user_id", None) if user else None,
        "user_name": full_name,
        "user_phone": phone,
        "user_email": email,
        "user_contact": contact_str,
        "store_name": store_name,
        "region": raw_region,
        "region_group": group,
        "region_group_label": resolve_region_group_label(raw_region),
    }
