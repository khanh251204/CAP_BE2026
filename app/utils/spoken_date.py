"""Đọc ngày phát sinh người dùng nói / nhập cho chi phí và ghi nợ."""
import re
from datetime import datetime
from typing import Any, Optional

# "25/11", "25-11-2026", "ngày 25 tháng 11", "25 tháng 11 năm 2026"
_DAY_MONTH = re.compile(
    r"(?:ngày\s*)?(\d{1,2})\s*(?:/|-|tháng)\s*(\d{1,2})(?:\s*(?:/|-|năm)\s*(\d{4}))?",
    re.IGNORECASE,
)


def parse_spoken_date(raw: Any) -> Optional[datetime]:
    """
    Nhận ngày/tháng (có hoặc không có năm) và ISO 'YYYY-MM-DD'. Không hiểu được → None (dùng hôm nay).
    Không nói năm: lấy năm nay; nếu thành ngày tương lai thì là năm trước ("25/12" nói vào tháng 1).
    """
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw
    text = str(raw).strip()

    match = _DAY_MONTH.fullmatch(text)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        now = datetime.now()
        try:
            value = datetime(int(year) if year else now.year, month, day)
            if not year and value.date() > now.date():
                value = value.replace(year=now.year - 1)
        except ValueError:
            return None
        return value

    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None
