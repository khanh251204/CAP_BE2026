"""Đổi chữ Zipformer (IN HOA, số viết bằng chữ) thành câu thường có chữ số cho LLM và giao diện."""
from typing import List

_ONES = {
    "không": 0, "linh": 0, "lẻ": 0, "một": 1, "mốt": 1, "hai": 2, "ba": 3,
    "bốn": 4, "tư": 4, "năm": 5, "lăm": 5, "nhăm": 5, "sáu": 6, "bảy": 7,
    "bẩy": 7, "tám": 8, "chín": 9,
}
_UNIT_HINTS = {
    "ký", "kg", "cân", "lạng", "lít", "lốc", "thùng", "két", "gói", "bao",
    "hộp", "lon", "chai", "cái", "ổ", "bịch", "vỉ", "bó", "tô", "ly", "phần",
    "dĩa", "đĩa", "nghìn", "ngàn", "triệu", "trăm", "củ", "xị", "đồng",
}


def _is_digit_word(tok: str) -> bool:
    return tok in _ONES or (tok.isdigit() and len(tok) == 1)


def _merge_spoken_decimals(out: List[str]) -> List[str]:
    """
    Gộp số thập phân nói: "<số> chấm/phẩy <các chữ số> <đơn vị>" -> "<số>.<chữ số> <đơn vị>".
    Vd: "hai phẩy 2 triệu" -> "2.2 triệu", "3 chấm hai 5 kg" -> "3.25 kg", "hai chấm 5 ký" -> "2.5 ký".
    Chỉ gộp khi ngay sau là đơn vị / nghìn / triệu, để không đụng "bàn hai chấm điểm".
    """
    res: List[str] = []
    k, n = 0, len(out)
    while k < n:
        tok = out[k]
        if tok in ("chấm", "phẩy") and res and (res[-1].isdigit() or res[-1] in _ONES):
            m = k + 1
            digits = []
            while m < n and len(digits) < 3 and _is_digit_word(out[m]):
                digits.append(str(_ONES[out[m]]) if out[m] in _ONES else out[m])
                m += 1
            if digits and m < n and out[m] in _UNIT_HINTS:
                left = res.pop()
                left = left if left.isdigit() else str(_ONES[left])
                res.append(f"{left}.{''.join(digits)}")
                k = m
                continue
        res.append(tok)
        k += 1
    return res


def format_spoken_text(raw_upper: str) -> str:
    """Chuyển đầu ra IN HOA viết chữ của Zipformer sang câu chuẩn có chữ số cho LLM & UI."""
    tokens = raw_upper.strip().lower().split()
    if not tokens:
        return ""
    out: List[str] = []
    i, n = 0, len(tokens)
    while i < n:
        if tokens[i] in _ONES or tokens[i] == "mười":
            j, val, consumed = i, 0, False
            if j + 1 < n and tokens[j] in _ONES and tokens[j + 1] == "trăm":
                if j + 2 < n and tokens[j + 2] == "rưỡi":
                    # "hai trăm rưỡi": để nguyên chữ cho bộ chuẩn hoá đọc thành 250.000 (tránh "200 rưỡi")
                    out += tokens[j:j + 3]
                    i = j + 3
                    continue
                val += _ONES[tokens[j]] * 100
                j += 2
                consumed = True
                if j < n and tokens[j] in ("linh", "lẻ") and j + 1 < n and tokens[j + 1] in _ONES:
                    val += _ONES[tokens[j + 1]]
                    j += 2
            if j < n and tokens[j] == "mười":
                val += 10
                j += 1
                consumed = True
                if j < n and tokens[j] in _ONES:
                    val += _ONES[tokens[j]]
                    j += 1
            elif j + 1 < n and tokens[j] in _ONES and tokens[j + 1] == "mươi":
                val += _ONES[tokens[j]] * 10
                j += 2
                consumed = True
                if j < n and tokens[j] in _ONES:
                    val += _ONES[tokens[j]]
                    j += 1
            elif consumed and j < n and tokens[j] in _ONES and val % 100 == 0:
                val += _ONES[tokens[j]] * 10
                j += 1
                if j < n and tokens[j] == "chục":  # "một trăm hai chục nghìn" = 120 nghìn, không phải 120 chục
                    j += 1
            elif not consumed and tokens[j] in _ONES:
                prev_tok = tokens[i - 1] if i > 0 else ""
                next_tok = tokens[i + 1] if i + 1 < n else ""
                if next_tok in _UNIT_HINTS or prev_tok in ("số", "bàn", "bán", "mua", "nhập", "lấy", "gọi", "thêm"):
                    val = _ONES[tokens[j]]
                    j += 1
                    consumed = True
            if consumed and j > i:
                out.append(str(val))
                i = j
                continue
        out.append(tokens[i])
        i += 1
    out = _merge_spoken_decimals(out)
    sentence = " ".join(out)
    return sentence[0].upper() + sentence[1:] if sentence else ""
