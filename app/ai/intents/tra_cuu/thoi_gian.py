"""
Đổi `thoi_gian` của LLM (hom_nay, thang_truoc, "20/12", "thang_11"...) thành tham số PeriodService.resolve_period.
LLM chỉ nêu lại mốc thời gian người dùng nói; ngày cụ thể luôn do backend tính.
"""
import re
from datetime import date, timedelta
from typing import Any, Optional, Tuple

from app.ai.intents.bao_cao.payload import _fold

Period = Tuple[dict, str]  # (tham số PeriodService, nhãn hiển thị)


def _vn(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _day(d: date, label: Optional[str] = None) -> Period:
    text = f"{label} ({_vn(d)})" if label else f"Ngày {_vn(d)}"
    return {"period_type": "DAY", "date_val": d.isoformat()}, text


def _range(start: date, end: date, label: Optional[str] = None) -> Period:
    params = {"period_type": "CUSTOM", "from_date": start.isoformat(), "to_date": end.isoformat()}
    return params, label or f"Từ {_vn(start)} đến {_vn(end)}"


def _month(year: int, month: int) -> Period:
    return {"period_type": "MONTH", "year": year, "month": month}, f"Tháng {month}/{year}"


def _quarter(year: int, quarter: int) -> Period:
    return {"period_type": "QUARTER", "year": year, "quarter": quarter}, f"Quý {quarter}/{year}"


def _year(year: int) -> Period:
    return {"period_type": "YEAR", "year": year}, f"Năm {year}"


def _parse_day(day: str, month: str, year: Optional[str], today: date) -> Optional[date]:
    """Không nói năm: lấy lần gần nhất đã qua ("20/12" hỏi vào tháng 1 -> năm trước)."""
    y = int(year) if year else today.year
    if y < 100:
        y += 2000
    try:
        d = date(y, int(month), int(day))
        return d.replace(year=y - 1) if not year and d > today else d
    except ValueError:
        return None


_DATE = r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?"


def _relative(s: str, today: date) -> Optional[Period]:
    this_q = (today.month - 1) // 3 + 1
    monday = today - timedelta(days=today.weekday())

    if re.search(r"\bhom kia\b|\bbua kia\b", s):
        return _day(today - timedelta(days=2), "Hôm kia")
    if re.search(r"\b(hom|bua|toi|dem|chieu|sang) qua\b", s):
        return _day(today - timedelta(days=1), "Hôm qua")
    m = re.search(r"\b(\d{1,3}) ngay (?:qua|gan day|vua qua|truoc)\b", s)
    if m and int(m.group(1)) > 0:
        n = int(m.group(1))
        return _range(today - timedelta(days=n - 1), today, f"{n} ngày qua")
    if re.search(r"\btuan (truoc|roi|vua roi|qua)\b", s):
        start = monday - timedelta(days=7)
        return _range(start, start + timedelta(days=6), "Tuần trước")
    if re.search(r"\btuan( nay)?\b", s):
        return {"period_type": "WEEK", "date_val": today.isoformat()}, "Tuần này"
    if re.search(r"\bthang (truoc|roi|vua roi|qua)\b", s):
        last = today.replace(day=1) - timedelta(days=1)
        return _month(last.year, last.month)
    m = re.search(r"\bthang (\d{1,2})(?:(?: nam |/| )(\d{4}))?\b", s)
    if m and 1 <= int(m.group(1)) <= 12:
        month = int(m.group(1))
        return _month(int(m.group(2)) if m.group(2) else today.year - (month > today.month), month)
    if re.search(r"\bthang( nay)?\b", s):
        return _month(today.year, today.month)
    if re.search(r"\bquy (truoc|roi|vua roi|qua)\b", s):
        return _quarter(today.year - 1, 4) if this_q == 1 else _quarter(today.year, this_q - 1)
    m = re.search(r"\bquy (\d)(?:(?: nam |/| )(\d{4}))?\b", s)
    if m and 1 <= int(m.group(1)) <= 4:
        q = int(m.group(1))
        return _quarter(int(m.group(2)) if m.group(2) else today.year - (q > this_q), q)
    if re.search(r"\bquy( nay)?\b", s):
        return _quarter(today.year, this_q)
    if re.search(r"\bnam (truoc|ngoai|roi|qua)\b", s):
        return _year(today.year - 1)
    m = re.search(r"\bnam (20\d{2})\b", s)
    if m:
        return _year(int(m.group(1)))
    if re.search(r"\b(nam nay|ca nam)\b", s):
        return _year(today.year)
    if re.search(r"\b(hom|bua) (nay|ni)\b|\b(sang|gio) gio\b|\btu sang\b", s):
        return _day(today, "Hôm nay")
    return None


def parse_period(value: Any, today: date) -> Optional[Period]:
    """None nếu không nhận ra mốc thời gian nào."""
    s = re.sub(r"\s+", " ", _fold(str(value or "")).replace("_", " ")).strip()
    if not s:
        return None

    iso = re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if iso:
        s = " - ".join(f"{d}/{m}/{y}" for y, m, d in iso)

    m = re.search(rf"\b{_DATE}\s*(?:-|den|toi)\s*(?:ngay )?{_DATE}\b", s)
    if m:
        g = m.groups()
        end = _parse_day(g[3], g[4], g[5], today)
        # Vế đầu không nói năm thì theo năm của vế sau ("25/12-05/01")
        start = _parse_day(g[0], g[1], g[2] or (str(end.year) if end else None), today)
        if start and end:
            if start > end and not g[2]:
                start = _parse_day(g[0], g[1], str(end.year - 1), today)
            if start and start <= end:
                return _range(start, end)
    m = re.search(rf"(?<![\d/]){_DATE}(?![\d/])", s)
    if m:
        d = _parse_day(*m.groups(), today)
        if d:
            return _day(d)
    return _relative(s, today)


def resolve_thoi_gian(value: Any, text: str, today: date, default: str = "hom_nay") -> Period:
    """Ưu tiên giá trị LLM trích; không đọc được thì tìm trong câu nói; vẫn không có thì dùng mặc định."""
    return parse_period(value, today) or parse_period(text, today) or parse_period(default, today)
