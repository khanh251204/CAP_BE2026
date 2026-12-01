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
    return column.ilike(f"%{clean}%")


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "D")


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
