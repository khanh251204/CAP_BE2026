import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional


# ---------------------------------------------------------------------------
# Số đọc bằng chữ (dưới 1000): "hai lăm" -> 25, "ba trăm" -> 300, "năm chục" -> 50
# ---------------------------------------------------------------------------
_VI_DIGITS = {
    "không": 0, "một": 1, "mốt": 1, "hai": 2, "ba": 3, "bốn": 4, "tư": 4,
    "năm": 5, "lăm": 5, "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9,
}
_VI_NUM_WORDS = list(_VI_DIGITS) + ["mười", "mươi", "chục", "trăm", "linh", "lẻ"]
_W = r"(?<![\wÀ-ỹ])(?:" + "|".join(sorted(_VI_NUM_WORDS, key=len, reverse=True)) + r")(?![\wÀ-ỹ])"
_VI_NUM_SEQ = rf"{_W}(?:\s+{_W})*"

_KG = r"(?:ki\s*lô\s*gam|kilogram|kí\s*lô|ký\s*lô|kilô|kilo|ký|kí|kg|cân)"
_BIG_WEIGHT = {"yến": Decimal(10), "tạ": Decimal(100), "tấn": Decimal(1000)}
_WEIGHT_UNIT = rf"(?:{_KG}|lạng|yến|tạ|tấn)"
_MONEY_UNIT = r"(?:nghìn|ngàn|k(?![\wÀ-ỹ])|triệu|tr(?![\wÀ-ỹ])|củ)"
_NUM = r"(?<![\d.,])(\d+(?:[.,]\d+)?)"


def parse_vi_number(tokens: List[str]) -> Optional[int]:
    """Đổi dãy chữ số tiếng Việt (< 1000) thành số. Không hiểu được -> None."""
    toks = [t.lower() for t in tokens]
    if not toks:
        return None
    total, i = 0, 0
    has_hundred = len(toks) >= 2 and toks[1] == "trăm"
    if has_hundred:
        if toks[0] not in _VI_DIGITS or toks[0] in ("lăm", "mốt", "không"):
            return None
        total, i = _VI_DIGITS[toks[0]] * 100, 2
        rest = toks[i:]
        if not rest:
            return total
        if rest[0] in ("linh", "lẻ"):
            if len(rest) == 2 and rest[1] in _VI_DIGITS and rest[1] not in ("lăm", "mốt"):
                return total + _VI_DIGITS[rest[1]]
            return None
        if len(rest) == 1 and rest[0] in _VI_DIGITS and rest[0] not in ("không",):
            # "hai trăm năm" (khẩu ngữ) = 250
            return total + _VI_DIGITS[rest[0]] * 10
    rest = toks[i:]
    if rest[0] == "mười":
        val, j = 10, 1
        if j < len(rest) and rest[j] in _VI_DIGITS and rest[j] not in ("không", "mốt"):
            val += _VI_DIGITS[rest[j]]
            j += 1
    elif rest[0] in _VI_DIGITS and len(rest) >= 2 and rest[1] in ("mươi", "chục"):
        if rest[0] in ("không", "lăm", "mốt", "một"):
            return None
        val, j = _VI_DIGITS[rest[0]] * 10, 2
        if j < len(rest) and rest[j] in _VI_DIGITS and rest[j] != "không":
            val += _VI_DIGITS[rest[j]]
            j += 1
    elif (len(rest) == 2 and rest[0] in _VI_DIGITS and rest[1] in ("lăm", "mốt", "tư")
          and rest[0] not in ("không", "một", "mốt", "lăm")):
        # "hai lăm" = 25, "ba mốt" = 31, "hai tư" = 24
        val, j = _VI_DIGITS[rest[0]] * 10 + _VI_DIGITS[rest[1]], 2
    elif len(rest) == 1 and rest[0] in _VI_DIGITS and rest[0] not in ("lăm", "mốt"):
        val, j = _VI_DIGITS[rest[0]], 1
    else:
        return None
    if j != len(rest):
        return None
    return total + val


def _to_decimal(raw: str) -> Decimal:
    """'1,5' -> 1.5; '1.000' (dấu chấm hàng nghìn) -> 1000."""
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        return Decimal(raw.replace(".", ""))
    return Decimal(raw.replace(",", "."))


def _fmt(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


class NormalizationService:
    """
    Dịch vụ chuẩn hóa từ vựng, đơn vị tính, từ lóng và phương ngữ (Normalization RAG).
    Hoạt động như một retrieval/dictionary layer độc lập, không nhồi context dài vào LLM.
    """

    DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "knowledge" / "normalization_data.json"

    def __init__(self, data_path: Optional[str | Path] = None):
        self.data_path = Path(data_path or self.DEFAULT_DATA_PATH)
        self.knowledge_entries: List[Dict[str, Any]] = []
        # (entry, compiled_pattern) đã sắp xếp cụm từ dài trước — build 1 lần thay vì mỗi request
        self._compiled_entries: List[Tuple[Dict[str, Any], "re.Pattern[str]"]] = []
        self._load_knowledge()

    @staticmethod
    def _term_pattern(term: str) -> "re.Pattern[str]":
        # Tránh match 'mi' trong 'bánh mì' / 'bánh mi'
        if term.lower() == "mi":
            raw = rf"(?<!bánh\s)(?<!banh\s)(?<!sơ\s)(?<!so\s)(?<![\wÀ-ỹ]){re.escape(term)}(?![\wÀ-ỹ])"
        else:
            raw = rf"(?<![\wÀ-ỹ]){re.escape(term)}(?![\wÀ-ỹ])"
        return re.compile(raw, flags=re.IGNORECASE)

    def _build_patterns(self):
        sorted_entries = sorted(
            self.knowledge_entries,
            key=lambda item: len(item["term"]),
            reverse=True
        )
        self._compiled_entries = [
            (entry, self._term_pattern(entry["term"].strip()))
            for entry in sorted_entries
        ]

    def _load_knowledge(self):
        """Nạp danh mục mapping chuẩn hóa từ JSON."""
        if not self.data_path.exists():
            print(f"[Warning] Không tìm thấy tệp chuẩn hóa tại {self.data_path}")
            self.knowledge_entries = []
            return

        try:
            with open(self.data_path, "r", encoding="utf-8") as f:
                self.knowledge_entries = json.load(f)
        except Exception as e:
            print(f"[Warning] Lỗi khi đọc {self.data_path}: {e}")
            self.knowledge_entries = []

        self._build_patterns()

    def retrieve_normalization_candidates(self, text: str) -> Dict[str, str]:
        """
        Trích xuất các ứng viên chuẩn hóa (term -> normalized) xuất hiện trong câu.
        Ví dụ: '20 cân cam' -> {'cân': 'kg'}
               'Bữa ni tui bán 5 cân cam' -> {'bữa ni': 'hôm nay', 'tui': 'tôi', 'cân': 'kg'}
        """
        if not text or not text.strip():
            return {}

        candidates: Dict[str, str] = {}
        for entry, pattern in self._compiled_entries:
            if pattern.search(text):
                candidates[entry["term"].strip()] = entry["normalized"].strip()

        return candidates

    def retrieve_candidates_metadata(self, text: str) -> List[Dict[str, Any]]:
        """Trả về toàn bộ metadata của các candidate xuất hiện trong text."""
        if not text or not text.strip():
            return []

        return [entry for entry, pattern in self._compiled_entries if pattern.search(text)]

    def _normalize_money(self, text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa các biểu thức tiền tệ tiếng Việt trong câu thoại thành số nguyên VND + đồng.
        Bảo vệ token tiền tệ khỏi việc bị quantity parser nhận nhầm thành số lượng hàng.
        """
        if not text or not text.strip():
            return text, {}

        normalized_text = text
        changes = {}

        def _rec(orig: str, val: int) -> str:
            res = f"{val} đồng"
            changes[orig] = res
            return res

        # 0. Số đọc bằng chữ đứng trước đơn vị tiền / khối lượng -> chữ số
        #    ("hai lăm ngàn" -> "25 ngàn", "ba ký" -> "3 ký", "năm chục nghìn" -> "50 nghìn")
        normalized_text = self._words_to_digits(normalized_text, changes)

        # 0b. Số thập phân + đơn vị tiền: "1,2 triệu" -> 1200000 đồng, "25.5k" -> 25500 đồng
        #     (3 chữ số sau dấu như "1.250 nghìn" là phân cách hàng nghìn, không xử lý ở đây)
        def repl_decimal_money(m):
            mult = 1000000 if m.group(3).lower() in ("triệu", "tr") else 1000
            frac = m.group(2)
            return _rec(m.group(0), int(m.group(1)) * mult + int(frac) * mult // (10 ** len(frac)))

        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)[.,](\d{1,2})\s*(triệu|tr|nghìn|ngàn|k)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_decimal_money, normalized_text, flags=re.IGNORECASE
        )

        # 1. X triệu / tr / củ rưỡi -> X.500.000 đồng
        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*(?:triệu|tr|củ)\s*rưỡi(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), int(m.group(1)) * 1000000 + 500000),
            normalized_text, flags=re.IGNORECASE
        )

        # 1b. "1 củ 2" -> 1.200.000 đồng (khẩu ngữ: củ = triệu)
        def repl_cu_y(m):
            y_str = m.group(2)
            y = int(y_str) * (100000 if len(y_str) == 1 else 10000)
            return _rec(m.group(0), int(m.group(1)) * 1000000 + y)

        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*củ\s+(\d{1,2})(?![\d\wÀ-ỹ])",
            repl_cu_y, normalized_text, flags=re.IGNORECASE
        )

        # 1c. "X củ" = X triệu khi đứng cuối câu / trước 'đồng' / sau động từ tiền
        #     (không đụng "2 củ khoai", "3 củ cải")
        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*củ(?=\s*(?:đồng\b|[.,!?;]|$))",
            lambda m: _rec(m.group(0), int(m.group(1)) * 1000000),
            normalized_text, flags=re.IGNORECASE
        )
        normalized_text = re.sub(
            r"((?:chi|trả|nợ|giá|hết|tổng|thu|đưa|mất|tốn|còn)\s+)(\d+)\s*củ"
            r"(?!\s*(?:cải|sen|hành|tỏi|khoai|gừng|nghệ|đậu|dền|kiệu|năng|từ|riềng|sả|quả))",
            lambda m: m.group(1) + _rec(m.group(0)[len(m.group(1)):], int(m.group(2)) * 1000000),
            normalized_text, flags=re.IGNORECASE
        )

        # 2. Pattern X triệu Y / XtrY (không theo sau bởi đơn vị hàng)
        def repl_x_tr_y(match):
            orig = match.group(0)
            x = int(match.group(1))
            y_str = match.group(2)
            if len(y_str) == 1:
                y = int(y_str) * 100000
            elif len(y_str) == 2:
                y = int(y_str) * 10000
            elif len(y_str) == 3:
                y = int(y_str) * 1000
            else:
                y = int(y_str)
            val = x * 1000000 + y
            res = f"{val} đồng"
            changes[orig] = res
            return res

        normalized_text = re.sub(
            r"\b(\d+)\s*(?:triệu|tr)\s*(\d{1,3})\b(?!\s*kg|\s*ký|\s*kí|\s*con|\s*cái|\s*bao|\s*thùng|\s*gói|\s*lạng)",
            repl_x_tr_y, normalized_text, flags=re.IGNORECASE
        )

        # 3. Pattern X triệu / Xtr (kể cả có hoặc không có chữ đồng)
        def repl_tr(match):
            orig = match.group(0)
            x = int(match.group(1))
            res = f"{x * 1000000} đồng"
            changes[orig] = res
            return res

        normalized_text = re.sub(r"\b(\d+)\s*(?:triệu|tr)(?:\s*đồng)?\b", repl_tr, normalized_text, flags=re.IGNORECASE)

        # 3b. X trăm nghìn / ngàn / k -> X * 100.000 đồng
        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*trăm\s*(?:nghìn|ngàn|k(?![\wÀ-ỹ]))(?:\s*đồng)?",
            lambda m: _rec(m.group(0), int(m.group(1)) * 100000),
            normalized_text, flags=re.IGNORECASE
        )

        # 3c. X nghìn / ngàn / k rưỡi -> X*1000 + 500 đồng; "25k5" -> 25.500 đồng
        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*(?:k|nghìn|ngàn)\s*rưỡi(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), int(m.group(1)) * 1000 + 500),
            normalized_text, flags=re.IGNORECASE
        )
        normalized_text = re.sub(
            r"(?<![\d.,])(\d+)\s*k(\d)(?!\d)",
            lambda m: _rec(m.group(0), int(m.group(1)) * 1000 + int(m.group(2)) * 100),
            normalized_text, flags=re.IGNORECASE
        )

        # 4. Pattern Xk / X nghìn / X ngàn (kể cả có hoặc không có chữ đồng)
        def repl_k(match):
            orig = match.group(0)
            x = int(match.group(1))
            res = f"{x * 1000} đồng"
            changes[orig] = res
            return res

        normalized_text = re.sub(r"\b(\d+)\s*(?:k|nghìn|ngàn)(?:\s*đồng)?\b", repl_k, normalized_text, flags=re.IGNORECASE)

        # 5. Chữ viết số tiền lớn
        word_money_patterns = [
            (r"\bmột\s*triệu\b", 1000000),
            (r"\bhai\s*triệu\b", 2000000),
            (r"\bba\s*triệu\b", 3000000),
            (r"\bbốn\s*triệu\b", 4000000),
            (r"\bnăm\s*triệu\b", 5000000),
            (r"\btám\s*triệu\b", 8000000),
            (r"\bmười\s*triệu\b", 10000000),
            (r"\bmười\s*lăm\s*triệu\b", 15000000),
            (r"\bhai\s*mươi\s*triệu\b", 20000000),
            (r"\bnăm\s*trăm\s*nghìn\b", 500000),
            (r"\bnăm\s*trăm\s*ngàn\b", 500000),
            (r"\bmột\s*trăm\s*nghìn\b", 100000),
            (r"\bmột\s*trăm\s*ngàn\b", 100000),
        ]
        for pat, val in word_money_patterns:
            def repl_word(m, v=val):
                orig = m.group(0)
                res = f"{v} đồng"
                changes[orig] = res
                return res
            normalized_text = re.sub(pat, repl_word, normalized_text, flags=re.IGNORECASE)

        normalized_text = re.sub(r"đồng\s+đồng", "đồng", normalized_text)
        return normalized_text, changes

    @staticmethod
    def _words_to_digits(text: str, changes: Dict[str, str]) -> str:
        """
        Đổi số đọc bằng chữ thành chữ số, CHỈ khi đứng ngay trước đơn vị tiền hoặc khối lượng
        (tránh đụng "năm" = năm dương lịch, "ba" = bố...).
        "một" đứng một mình trước đơn vị khối lượng được giữ nguyên vì thường mang nghĩa
        "mỗi" ("25k một ký"), trừ khi có "rưỡi" theo sau ("một ký rưỡi" = 1,5 kg).
        """
        pattern = re.compile(
            rf"({_VI_NUM_SEQ})(?=\s*(?:{_MONEY_UNIT}|{_WEIGHT_UNIT}(?![\wÀ-ỹ])|lạng))",
            flags=re.IGNORECASE,
        )

        def repl(m):
            orig = m.group(1)
            tokens = orig.split()
            after = text[m.end():]
            if len(tokens) == 1 and tokens[0].lower() in ("một", "mốt"):
                is_weight = re.match(rf"\s*{_WEIGHT_UNIT}", after, flags=re.IGNORECASE)
                has_half = re.match(rf"\s*{_WEIGHT_UNIT}\s*rưỡi", after, flags=re.IGNORECASE)
                if is_weight and not has_half:
                    return orig
            # "năm" đứng sau "tháng/hôm/ngày" là thời gian, không phải số
            before = text[:m.start()]
            if re.search(r"(?:tháng|ngày|hôm|tuần|lúc)\s*$", before, flags=re.IGNORECASE):
                return orig
            value = parse_vi_number(tokens)
            if value is None:
                return orig
            changes[orig] = str(value)
            return str(value)

        return pattern.sub(repl, text)

    @staticmethod
    def _normalize_weight(text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa khối lượng về kg (đơn vị gốc hệ thống):
          ký / kí / cân / kilô -> kg; 1 lạng = 0,1 kg; 1 yến = 10 kg; 1 tạ = 100 kg; 1 tấn = 1000 kg;
          "nửa ký" = 0,5 kg; "ba ký rưỡi" = 3,5 kg; "2 ký 3 lạng" = 2,3 kg.
        Chỉ đổi khi có số lượng (hoặc "nửa") đứng trước, để không đụng "cân" là động từ.
        """
        if not text or not text.strip():
            return text, {}
        changes: Dict[str, str] = {}
        half = Decimal("0.5")
        lang = Decimal("0.1")

        def rec(orig: str, kg: Decimal) -> str:
            res = f"{_fmt(kg)} kg"
            changes[orig] = res
            return res

        flags = re.IGNORECASE
        end = r"(?![\wÀ-ỹ])"

        # "nửa ký" / "nửa lạng" / "nửa yến"...
        text = re.sub(rf"(?<![\wÀ-ỹ])nửa\s*{_KG}{end}", lambda m: rec(m.group(0), half), text, flags=flags)
        text = re.sub(rf"(?<![\wÀ-ỹ])nửa\s*lạng{end}", lambda m: rec(m.group(0), half * lang), text, flags=flags)
        text = re.sub(
            rf"(?<![\wÀ-ỹ])nửa\s*(yến|tạ|tấn){end}",
            lambda m: rec(m.group(0), half * _BIG_WEIGHT[m.group(1).lower()]), text, flags=flags,
        )
        # "25k một cân" / "mỗi cân" / "25k/cân" -> kg (giá theo kg); "cân" động từ giữ nguyên
        text = re.sub(r"(?<![\wÀ-ỹ])(một|mỗi)\s*cân(?![\wÀ-ỹ])", r"\1 kg", text, flags=flags)
        text = re.sub(r"/\s*cân(?![\wÀ-ỹ])", "/kg", text, flags=flags)
        # "một ký rưỡi" -> 1 ký rưỡi (để luật bên dưới xử lý)
        text = re.sub(rf"(?<![\wÀ-ỹ])(?:một|mốt)(?=\s*{_WEIGHT_UNIT}\s*rưỡi)", "1", text, flags=flags)

        # "2 ký 3 lạng" -> 2.3 kg
        text = re.sub(
            rf"{_NUM}\s*{_KG}\s+(\d+)\s*lạng{end}",
            lambda m: rec(m.group(0), _to_decimal(m.group(1)) + Decimal(m.group(2)) * lang), text, flags=flags,
        )
        # "3 ký rưỡi" -> 3.5 kg ; "3 ký" / "3 cân" -> 3 kg
        text = re.sub(
            rf"{_NUM}\s*{_KG}\s*rưỡi{end}",
            lambda m: rec(m.group(0), _to_decimal(m.group(1)) + half), text, flags=flags,
        )
        text = re.sub(
            rf"{_NUM}\s*{_KG}{end}",
            lambda m: rec(m.group(0), _to_decimal(m.group(1))), text, flags=flags,
        )
        # "5 lạng" -> 0.5 kg ; "2 lạng rưỡi" -> 0.25 kg
        text = re.sub(
            rf"{_NUM}\s*lạng(\s*rưỡi)?{end}",
            lambda m: rec(m.group(0), (_to_decimal(m.group(1)) + (half if m.group(2) else 0)) * lang),
            text, flags=flags,
        )
        # "2 yến" -> 20 kg ; "1 tạ rưỡi" -> 150 kg
        text = re.sub(
            rf"{_NUM}\s*(yến|tạ|tấn)(\s*rưỡi)?{end}",
            lambda m: rec(
                m.group(0),
                (_to_decimal(m.group(1)) + (half if m.group(3) else 0)) * _BIG_WEIGHT[m.group(2).lower()],
            ),
            text, flags=flags,
        )
        return text, changes

    def normalize(self, text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa câu văn bản một cách thận trọng (conservative):
        1. Chuẩn hóa an toàn tiền tệ (money expressions)
        2. Chuẩn hóa từ vựng, đơn vị và phương ngữ từ dictionary
        
        Trả về:
            (normalized_text, changes_dict)
        """
        if not text or not text.strip():
            return text, {}

        normalized_text = text
        changes_applied = {}

        # 1. Chuẩn hóa money
        normalized_text, money_changes = self._normalize_money(normalized_text)
        changes_applied.update(money_changes)

        # 1b. Chuẩn hóa khối lượng về kg (ký/cân/lạng/yến/tạ/tấn, nửa, rưỡi)
        normalized_text, weight_changes = self._normalize_weight(normalized_text)
        changes_applied.update(weight_changes)

        # 2. Trích xuất các candidate chuẩn hóa dictionary
        candidates = self.retrieve_normalization_candidates(normalized_text)
        if candidates:
            # Sắp xếp theo độ dài giảm dần để cụm từ dài được thay thế trước
            sorted_terms = sorted(candidates.keys(), key=lambda t: len(t), reverse=True)

            for term in sorted_terms:
                target_norm = candidates[term]

                pattern = self._term_pattern(term)

                def replace_fn(match):
                    original_chunk = match.group(0)
                    if original_chunk and original_chunk[0].isupper():
                        return target_norm.capitalize()
                    return target_norm

                new_text, count = pattern.subn(replace_fn, normalized_text)
                if count > 0:
                    normalized_text = new_text
                    changes_applied[term] = target_norm

        # Chuẩn hóa lại khoảng trắng thừa nếu có
        normalized_text = re.sub(r"\s+", " ", normalized_text).strip()

        return normalized_text, changes_applied

