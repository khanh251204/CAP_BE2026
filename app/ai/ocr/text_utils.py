"""Xử lý văn bản OCR thuần Python (không phụ thuộc cv2 / torch)."""
import re
import unicodedata
from difflib import SequenceMatcher
from typing import List, Optional


def strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def collapse_repeats(text: str, max_run: int = 3) -> str:
    """Cắt đoạn lặp vô hạn của model (cùng một dòng lặp > max_run lần liên tiếp, bỏ qua số thứ tự đầu dòng)."""
    out, run, prev = [], 0, None
    for line in (text or "").splitlines():
        key = re.sub(r"^\s*\d+[.)]\s*", "", line).strip()
        run = run + 1 if key == prev else 1
        prev = key
        if run <= max_run:
            out.append(line)
    return "\n".join(out)


_NUM_RE = re.compile(r"\d[\d.,]*\d|\d")


def numbers(text: str) -> List[str]:
    """Mọi số trong văn bản, bỏ dấu phân cách nghìn: '1.250.000' -> '1250000'."""
    return [re.sub(r"\D", "", m) for m in _NUM_RE.findall(text or "")]


_NUM = r"(\d[\d.,]*)"
# Ưu tiên nhãn nói rõ "tổng phải trả"; cố ý không khớp "tổng điểm", "tổng số lượng"... để khỏi lấy nhầm.
_TOTAL_PATTERNS = [
    re.compile(r"tong\s*(?:so\s*)?(?:tien\s*)?(?:can\s*)?thanh\s*toan[^\d\n]{0,12}" + _NUM),
    re.compile(r"tong\s*cong[^\d\n]{0,12}" + _NUM),
    re.compile(r"tien\s*thanh\s*toan\b[^\n]*?" + _NUM + r"[ \t|]*$", re.M),
    re.compile(r"thanh\s*tien\s*tong[^\d\n]{0,12}" + _NUM),
    re.compile(r"\btong\s*tien\b[^\d\n]{0,12}" + _NUM),
]


def extract_total(text: str) -> Optional[int]:
    """Tổng tiền phải trả trên phiếu: lần xuất hiện cuối của nhãn ưu tiên cao nhất. Không có thì None."""
    s = strip_accents((text or "").lower())
    for pat in _TOTAL_PATTERNS:
        found = pat.findall(s)
        if found:
            digits = re.sub(r"\D", "", found[-1])
            if digits:
                return int(digits)
    return _total_by_similar_label(s)


# Nhãn bị rơi chữ ("tng cng", "tong tin can thanh toan") hoặc số nằm ở dòng dưới. Xếp theo độ ưu tiên.
_TOTAL_LABELS = ("tong tien can thanh toan", "tong thanh toan", "tong cong", "tien thanh toan", "tong tien")
_LABEL_SIMILARITY = 0.85


def _total_by_similar_label(s: str) -> Optional[int]:
    lines = [line.strip() for line in s.splitlines() if line.strip()]
    best = None
    for i, line in enumerate(lines):
        m = re.fullmatch(r"([^\d]+?)[\s:.]*(\d[\d.,]*)?\s*(?:d|dong|vnd|₫)?", line)
        if not m:
            continue
        label = re.sub(r"[^a-z ]", "", m.group(1)).strip()
        score, rank = max((SequenceMatcher(None, label, known).ratio(), -k) for k, known in enumerate(_TOTAL_LABELS))
        if score < _LABEL_SIMILARITY:
            continue
        number = m.group(2)
        if not number and i + 1 < len(lines):
            below = re.fullmatch(r"(\d[\d.,]*)\s*(?:d|dong|vnd|₫)?", lines[i + 1])
            number = below.group(1) if below else None
        digits = re.sub(r"\D", "", number or "")
        # Bằng độ ưu tiên thì lấy dòng dưới cùng của phiếu
        if digits and (best is None or rank >= best[0]):
            best = (rank, int(digits))
    return best[1] if best else None
