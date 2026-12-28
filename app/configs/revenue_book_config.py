"""Mẫu sổ và ngưỡng doanh thu của hộ kinh doanh. Luật đổi thì sửa ở đây, không sửa chỗ khác."""
from decimal import Decimal
from typing import Dict

FORM_CODE = "S1a-HKD"
FORM_BASIS = "Kèm theo Thông tư số 152/2025/TT-BTC ngày 31 tháng 12 năm 2025 của Bộ trưởng Bộ Tài chính"
FORM_TITLE = "SỔ DOANH THU BÁN HÀNG HÓA, DỊCH VỤ"
SIGNER_TITLE = "NGƯỜI ĐẠI DIỆN HỘ KINH DOANH/ CÁ NHÂN KINH DOANH"

# Năm bắt đầu áp dụng -> mức doanh thu/năm từ đó trở xuống thì chưa phải nộp thuế GTGT, TNCN
THRESHOLDS: Dict[int, Dict] = {
    2026: {"amount": Decimal("1000000000"), "basis": "Nghị định 141/2026/NĐ-CP"},
}
NEAR_RATIO = Decimal("0.8")


def threshold_for(year: int):
    """Ngưỡng của năm đó; None với năm trước khi có quy định trong bảng."""
    years = [y for y in THRESHOLDS if y <= year]
    return THRESHOLDS[max(years)] if years else None
