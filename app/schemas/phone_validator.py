import re
from typing import Annotated, Optional

from pydantic import AfterValidator

_ALLOWED_CHARS = re.compile(r"^\+?[0-9\s.()-]+$")
# Di động 10 số, cố định 10-11 số (đầu 0); tổng đài 1800 / 1900
_VALID_DIGITS = re.compile(r"^(0\d{9,10}|1[89]00\d{4,6})$")


def validate_partner_phone(value: Optional[str]) -> Optional[str]:
    """Số điện thoại khách hàng / nhà cung cấp. Để trống được; giữ nguyên cách viết của người dùng."""
    if value is None or not value.strip():
        return value
    text = value.strip()
    digits = re.sub(r"[^0-9]", "", text)
    # Cùng quy tắc quy đổi +84 -> 0 với duplicate_guard.normalize_phone
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
    if not _ALLOWED_CHARS.match(text) or not _VALID_DIGITS.match(digits):
        raise ValueError("Số điện thoại không hợp lệ (ví dụ: 0901234567)")
    return text


PartnerPhone = Annotated[Optional[str], AfterValidator(validate_partner_phone)]
