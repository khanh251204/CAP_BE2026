import json
import re
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional


_BASE_UNITS = {
    "không": 0, "khong": 0,
    "một": 1, "mot": 1, "mốt": 1,
    "hai": 2,
    "ba": 3,
    "bốn": 4, "bon": 4, "tư": 4, "tu": 4,
    "năm": 5, "nam": 5, "lăm": 5, "lam": 5, "nhăm": 5, "nham": 5,
    "sáu": 6, "sau": 6,
    "bảy": 7, "bẩy": 7, "bay": 7,
    "tám": 8, "tam": 8,
    "chín": 9, "chin": 9,
}
_SHORTHAND_UNITS = {"mốt": 1, "mot": 1, "tư": 4, "tu": 4, "lăm": 5, "lam": 5, "nhăm": 5, "nham": 5}
_TENS_LEADING = {k: v for k, v in _BASE_UNITS.items() if 2 <= v <= 9 and k not in ("mốt", "mot", "tư", "tu", "lăm", "lam", "nhăm", "nham")}
_HUNDRED_LEADING = {k: v for k, v in _BASE_UNITS.items() if 1 <= v <= 9 and k not in ("mốt", "mot", "tư", "tu", "lăm", "lam", "nhăm", "nham")}


def parse_vi_number(tokens: List[str]) -> Optional[int]:
    """
    Chuyển danh sách từ số tiếng Việt (0..999) sang số nguyên.
    Trả về None nếu cụm từ mơ hồ hoặc không hợp lệ (vd: 'hai trăm năm', 'ba bốn', 'lăm mươi').
    """
    if not tokens:
        return None
    toks = [t.strip().lower() for t in tokens if t and t.strip()]
    n = len(toks)
    if n == 0 or n > 5:
        return None

    if n == 1:
        t = toks[0]
        if t == "mười" or t == "muoi":
            return 10
        return _BASE_UNITS.get(t)

    if n == 2:
        a, b = toks
        if a in ("mười", "muoi"):
            u = _BASE_UNITS.get(b)
            if u is not None and 1 <= u <= 9 and b not in ("mốt", "mot"):
                return 10 + u
            return None
        if a in _TENS_LEADING and b in ("mươi", "muoi"):
            return _TENS_LEADING[a] * 10
        if a in _TENS_LEADING and b in _SHORTHAND_UNITS:
            return _TENS_LEADING[a] * 10 + _SHORTHAND_UNITS[b]
        if a in _HUNDRED_LEADING and b in ("trăm", "tram"):
            return _HUNDRED_LEADING[a] * 100
        return None

    if n == 3:
        a, b, c = toks
        if a in _TENS_LEADING and b in ("mươi", "muoi") and c in _BASE_UNITS and 1 <= _BASE_UNITS[c] <= 9:
            return _TENS_LEADING[a] * 10 + _BASE_UNITS[c]
        if a in _HUNDRED_LEADING and b in ("trăm", "tram") and c in ("mười", "muoi"):
            return _HUNDRED_LEADING[a] * 100 + 10
        return None

    if n == 4:
        a, b, c, d = toks
        if a not in _HUNDRED_LEADING or b not in ("trăm", "tram"):
            return None
        h = _HUNDRED_LEADING[a] * 100
        if c in ("linh", "lẻ", "le"):
            u = _BASE_UNITS.get(d)
            if u is not None and 1 <= u <= 9 and d not in ("mốt", "mot"):
                return h + u
            return None
        if c in ("mười", "muoi"):
            u = _BASE_UNITS.get(d)
            if u is not None and 1 <= u <= 9 and d not in ("mốt", "mot"):
                return h + 10 + u
            return None
        if c in _TENS_LEADING and d in ("mươi", "muoi"):
            return h + _TENS_LEADING[c] * 10
        if c in _TENS_LEADING and d in _SHORTHAND_UNITS:
            return h + _TENS_LEADING[c] * 10 + _SHORTHAND_UNITS[d]
        return None

    # n == 5
    a, b, c, d, e = toks
    if (
        a in _HUNDRED_LEADING
        and b in ("trăm", "tram")
        and c in _TENS_LEADING
        and d in ("mươi", "muoi")
        and e in _BASE_UNITS
        and 1 <= _BASE_UNITS[e] <= 9
    ):
        return _HUNDRED_LEADING[a] * 100 + _TENS_LEADING[c] * 10 + _BASE_UNITS[e]
    return None


class NormalizationService:
    """
    Dịch vụ chuẩn hóa từ vựng, đơn vị tính, từ lóng và phương ngữ (Normalization RAG).
    Hoạt động như một retrieval/dictionary layer độc lập, không nhồi context dài vào LLM.
    """

    DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "knowledge" / "normalization_data.json"

    _WORD_DIGITS = {
        "một": 1, "mot": 1, "hai": 2, "ba": 3, "bốn": 4, "bon": 4,
        "năm": 5, "nam": 5, "sáu": 6, "sau": 6, "bảy": 7, "bẩy": 7, "bay": 7,
        "tám": 8, "tam": 8, "chín": 9, "chin": 9, "mười": 10, "muoi": 10,
    }
    _MONEY_CONTEXT_VERB = (
        r"(?:giá|gia|hết|het|tổng cộng|tổng|tong|chi|trả|tra|đóng|dong|thanh toán|ghi nợ|nợ|no|"
        r"thu|bù|bu|cọc|coc|thuế|thue|phí|phi|lương|luong|tiền|tien|mỗi\s+\w+)"
    )

    def __init__(self, data_path: Optional[str | Path] = None):
        self.data_path = Path(data_path or self.DEFAULT_DATA_PATH)
        self.knowledge_entries: List[Dict[str, Any]] = []
        # (entry, compiled_pattern) đã sắp xếp cụm từ dài trước — build 1 lần thay vì mỗi request
        self._compiled_entries: List[Tuple[Dict[str, Any], "re.Pattern[str]"]] = []
        self._load_knowledge()

    @staticmethod
    def _term_pattern(term: str) -> "re.Pattern[str]":
        low = term.lower().strip()
        # Tránh match 'mi' trong 'bánh mì'/'bánh mi', 'áo sơ mi'/'sơ mi', hoặc tên riêng sau danh xưng
        if low == "mi":
            raw = (
                r"(?<!bánh\s)(?<!banh\s)(?<!sơ\s)(?<!so\s)"
                r"(?<!anh\s)(?<!chị\s)(?<!chi\s)(?<!em\s)(?<!cô\s)(?<!co\s)"
                r"(?<!chú\s)(?<!chu\s)(?<!bác\s)(?<!bac\s)(?<!ông\s)(?<!ong\s)(?<!bà\s)(?<!ba\s)(?<!bé\s)(?<!be\s)"
                rf"(?<![\wÀ-ỹ]){re.escape(term)}(?![\wÀ-ỹ])"
            )
        # 'cân' chỉ chuẩn hóa thành 'kg' khi đứng sau số lượng hoặc từ định lượng (group 1 giữ nguyên)
        elif low == "cân":
            raw = (
                r"(\b(?:\d+(?:[.,]\d+)?|một|hai|ba|bốn|năm|sáu|bảy|bẩy|tám|chín|mười|nửa|mấy|vài|mỗi)\s+)"
                rf"{re.escape(term)}(?![\wÀ-ỹ])"
            )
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
            self.knowledge_entries = []
            return

        try:
            with open(self.data_path, "r", encoding="utf-8") as f:
                self.knowledge_entries = json.load(f)
        except Exception:
            self.knowledge_entries = []

        self._build_patterns()

    def retrieve_normalization_candidates(self, text: str) -> Dict[str, str]:
        """
        Trích xuất các ứng viên chuẩn hóa (term -> normalized) xuất hiện trong câu.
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

    @classmethod
    def _parse_leading_int(cls, token: str) -> Optional[int]:
        t = token.strip().lower()
        if t in cls._WORD_DIGITS:
            return cls._WORD_DIGITS[t]
        try:
            return int(t)
        except ValueError:
            return None

    def _normalize_money(self, text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa các biểu thức tiền tệ tiếng Việt trong câu thoại thành số nguyên VND + đồng.
        Bảo vệ token tiền tệ khỏi việc bị quantity parser nhận nhầm thành số lượng hàng,
        đồng thời tránh chuyển nhầm từ chỉ số lượng/rau củ ("5 củ cải", "2 trăm bao").
        """
        if not text or not text.strip():
            return text, {}

        normalized_text = text
        changes: Dict[str, str] = {}
        num_tok = r"(\d+|một|mot|hai|ba|bốn|bon|năm|nam|sáu|sau|bảy|bẩy|bay|tám|tam|chín|chin|mười|muoi)"

        def _rec(orig: str, val: int) -> str:
            res = f"{val} đồng"
            changes[orig] = res
            return res

        # 0a. Số tiền VND có dấu chấm phân cách hàng nghìn kèm đ/đồng/vnđ/vnd (vd: 3.341.500đ, 82.500đ, 190.000đ/kg)
        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ.,])(\d{1,3}(?:\.\d{3})+)\s*(?:đồng|vnđ|vnd|đ)(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), int(m.group(1).replace(".", ""))),
            normalized_text,
            flags=re.IGNORECASE,
        )
        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ.,])(\d{4,})\s*(?:vnđ|vnd|đ)(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), int(m.group(1))),
            normalized_text,
            flags=re.IGNORECASE,
        )
        # 0b. Số lượng hàng nghìn có dấu chấm đứng ngay trước đơn vị hàng (vd: "20.000 lốc" -> "20000 lốc")
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,])(\d{{1,3}}(?:\.\d{{3}})+)(?=\s+{self._QTY_UNITS}\b)",
            lambda m: m.group(1).replace(".", ""),
            normalized_text,
            flags=re.IGNORECASE,
        )
        # 0c. Số tiền hàng nghìn có dấu chấm đứng trơ trọi trong ngữ cảnh giao dịch (vd: "25.000" -> "25000 đồng")
        if re.search(
            r"(?<![\wÀ-ỹ])(?:bán|mua|nhập|chi|trả|thu|nợ|giá|hết|tổng|chuyển khoản|tiền)(?![\wÀ-ỹ])",
            normalized_text,
            flags=re.IGNORECASE,
        ):
            normalized_text = re.sub(
                rf"(?<![\wÀ-ỹ.,])(\d{{1,3}}(?:\.\d{{3}})+)(?!\s*(?:{self._QTY_UNITS}\b|đồng|vnđ|vnd|đ|k\b|nghìn|ngàn|triệu|tr\b))(?![\wÀ-ỹ.,])",
                lambda m: _rec(m.group(0), int(m.group(1).replace(".", ""))),
                normalized_text,
                flags=re.IGNORECASE,
            )

        # 0d. "X nghìn Y trăm" / "X nghìn 800" -> X*1000 + Y*100 ("1 nghìn 8 trăm", "1 nghìn 800" -> 1800 đồng)
        #     Chạy trước các luật "trăm" bên dưới để "8 trăm" không bị đọc thành 800.000.
        not_goods = rf"(?!\s*(?:{self._QTY_UNITS}\b|nghìn|ngàn|k\b|triệu|tr\b|củ|xị|chục))"
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*(?:nghìn|ngàn)\s+{num_tok}\s*trăm(?:\s*đồng)?(?![\wÀ-ỹ]){not_goods}",
            lambda m: (
                _rec(m.group(0), self._parse_leading_int(m.group(1)) * 1000 + self._parse_leading_int(m.group(2)) * 100)
                if self._parse_leading_int(m.group(1)) is not None and (self._parse_leading_int(m.group(2)) or 0) in range(1, 10)
                else m.group(0)
            ),
            normalized_text,
            flags=re.IGNORECASE,
        )
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*(?:nghìn|ngàn)\s+([1-9]\d\d)(?:\s*đồng)?(?![\wÀ-ỹ\d.,]){not_goods}",
            lambda m: (
                _rec(m.group(0), self._parse_leading_int(m.group(1)) * 1000 + int(m.group(2)))
                if self._parse_leading_int(m.group(1)) is not None
                else m.group(0)
            ),
            normalized_text,
            flags=re.IGNORECASE,
        )
        # Cùng dạng nhưng theo sau là đơn vị hàng -> số lượng ("nhập 1 nghìn 200 cái ly" -> "nhập 1200 cái ly")
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*(?:nghìn|ngàn)\s+([1-9]\d\d)(?=\s+{self._QTY_UNITS}\b)",
            lambda m: (
                str(self._parse_leading_int(m.group(1)) * 1000 + int(m.group(2)))
                if self._parse_leading_int(m.group(1)) is not None
                else m.group(0)
            ),
            normalized_text,
            flags=re.IGNORECASE,
        )
        # 0e. "X trăm Y chục nghìn" -> (X*100 + Y*10) nghìn ("1 trăm 2 chục nghìn" -> 120000, không phải 1.200.000)
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*trăm\s+{num_tok}\s*chục\s*(?:nghìn|ngàn|k)(?:\s*đồng)?(?![\wÀ-ỹ])",
            lambda m: (
                _rec(m.group(0), (self._parse_leading_int(m.group(1)) * 100 + self._parse_leading_int(m.group(2)) * 10) * 1000)
                if self._parse_leading_int(m.group(1)) is not None and (self._parse_leading_int(m.group(2)) or 0) in range(1, 10)
                else m.group(0)
            ),
            normalized_text,
            flags=re.IGNORECASE,
        )

        # 0. Các mẫu tiền đời thường từ BE-v2 (lít + tiền, trăm + số/rưỡi, trăm cuối câu)
        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ])(\d+)\s*lít(?=\s+tiền\b)",
            lambda m: _rec(m.group(0), int(m.group(1)) * 100_000),
            normalized_text,
            flags=re.IGNORECASE,
        )

        price_cue = r"(giá|hết|tổng cộng|tổng|mỗi\s+\w+)"

        def _repl_tram_prefixed(m):
            val = int(m.group(2)) * 100_000
            tail = m.group(3)
            if tail:
                val += 50_000 if tail.lower() == "rưỡi" else int(tail) * 10_000
            return f"{m.group(1)} {_rec(m.group(0), val)}"

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){price_cue}\s+(\d+)\s*trăm(?:\s+(rưỡi|\d))?(?!\d)"
            r"(?!\s*(?:nghìn|ngàn|k\b|triệu|tr\b|đồng|cái|chai|lon|thùng|gói|con|bao|hộp|kg|ký|kí|cân|lạng|lít|người))",
            _repl_tram_prefixed,
            normalized_text,
            flags=re.IGNORECASE,
        )

        if re.search(r"(?<![\wÀ-ỹ])(?:chi|trả|đóng|thanh toán|tiền|nợ|giá|hết|tổng)\b", normalized_text, flags=re.IGNORECASE):
            def _repl_tram_end(m):
                val = int(m.group(1)) * 100_000
                tail = m.group(2)
                if tail:
                    val += 50_000 if tail.lower() == "rưỡi" else int(tail) * 10_000
                return _rec(m.group(0), val)

            normalized_text = re.sub(
                r"(?<![\wÀ-ỹ])(\d+)\s*trăm(?:\s+(rưỡi|\d))?(?=\s*[.,!?]*\s*$)",
                _repl_tram_end,
                normalized_text,
                flags=re.IGNORECASE,
            )

        # 1. X triệu/tr/củ rưỡi -> X.500.000 đồng
        def repl_tr_ruoi(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 1_000_000 + 500_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*(?:triệu|tr|củ)\s*rưỡi(?![\wÀ-ỹ])",
            repl_tr_ruoi, normalized_text, flags=re.IGNORECASE
        )

        # 2. X triệu/tr/củ Y (vd: "1 củ 2" -> 1200000, "2tr5" -> 2500000, "một triệu hai" -> 1200000)
        def repl_x_tr_y(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            y_str = m.group(2).strip().lower()
            if y_str.isdigit():
                if len(y_str) == 1:
                    y = int(y_str) * 100_000
                elif len(y_str) == 2:
                    y = int(y_str) * 10_000
                elif len(y_str) == 3:
                    y = int(y_str) * 1_000
                else:
                    y = int(y_str)
            else:
                w_map = {"một": 1, "mốt": 1, "hai": 2, "ba": 3, "bốn": 4, "tư": 4, "năm": 5, "lăm": 5, "sáu": 6, "bảy": 7, "bẩy": 7, "tám": 8, "chín": 9}
                wy = w_map.get(y_str)
                if wy is None:
                    return m.group(0)
                y = wy * 100_000
            return _rec(m.group(0), x * 1_000_000 + y)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*(?:triệu|tr|củ)\s*(\d{{1,3}}|một|mốt|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín)(?![\wÀ-ỹ])"
            r"(?!\s*(?:trăm|mươi|muoi|nghìn|ngàn|k\b|kg|ký|kí|con|cái|bao|thùng|gói|lạng|hộp|chai|lon|bó|tô|ly|cải))",
            repl_x_tr_y, normalized_text, flags=re.IGNORECASE
        )

        # 3. X triệu / tr / củ (hỗ trợ cả số thập phân như "1.5 triệu", "1,5 triệu"; củ tránh danh từ rau củ)
        def repl_tr_decimal(m):
            raw_num = m.group(1).replace(",", ".")
            try:
                val = int(round(float(raw_num) * 1_000_000))
            except ValueError:
                return m.group(0)
            return _rec(m.group(0), val)

        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ.,])(\d+[.,]\d+)\s*(?:triệu|tr)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_tr_decimal, normalized_text, flags=re.IGNORECASE
        )

        def repl_tr(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 1_000_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*(?:triệu|tr)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_tr, normalized_text, flags=re.IGNORECASE
        )
        veggie_guard = r"(?!\s*(?:cải|hành|tỏi|gừng|nghệ|sen|năng|khoai|kiệu|đậu|dền|sắn|su|riềng|gấc|cà|mì|từ))"
        # 'củ' đứng cuối câu hoặc trước 'đồng' -> triệu (tránh '5 củ cải', '3 củ sen tươi')
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*củ(?:\s*đồng\b|(?=\s*[.,!?]*\s*$))",
            repl_tr, normalized_text, flags=re.IGNORECASE
        )
        # 'củ' đi sau động từ/từ ngữ cảnh tiền (Chi 1 củ sửa tủ lạnh, nợ 2 củ...) -> triệu
        if re.search(rf"(?<![\wÀ-ỹ]){self._MONEY_CONTEXT_VERB}\b", normalized_text, flags=re.IGNORECASE):
            normalized_text = re.sub(
                rf"(?<![\wÀ-ỹ.,]){num_tok}\s*củ(?![\wÀ-ỹ])" + veggie_guard,
                repl_tr, normalized_text, flags=re.IGNORECASE
            )

        # 4. X nghìn/ngàn/k/cành rưỡi -> X*1000 + 500 đồng
        def repl_k_ruoi(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 1000 + 500)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*(?:k|nghìn|ngàn|cành)\s*rưỡi(?![\wÀ-ỹ])",
            repl_k_ruoi, normalized_text, flags=re.IGNORECASE
        )

        # 4b. Viết/nói tắt hàng trăm đồng: "25k5" -> 25500
        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ.,])(\d+)k(\d)(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), int(m.group(1)) * 1000 + int(m.group(2)) * 100),
            normalized_text, flags=re.IGNORECASE
        )

        # 4c. "X chục nghìn / triệu": "năm chục nghìn" -> 50000, "2 chục triệu" -> 20000000
        def repl_chuc_tien(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            scale = 1_000_000 if m.group(2).lower() in ("triệu", "tr") else 1_000
            return _rec(m.group(0), x * 10 * scale)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*chục\s*(nghìn|ngàn|k|triệu|tr)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_chuc_tien, normalized_text, flags=re.IGNORECASE
        )

        # 4d. "X trăm Y nghìn" (Y là một chữ số): "hai trăm năm nghìn" -> 250000, cùng cách hiểu với mục 6
        def repl_tram_y_nghin(m):
            x = self._parse_leading_int(m.group(1))
            y = _BASE_UNITS.get(m.group(2).lower()) if not m.group(2).isdigit() else int(m.group(2))
            if x is None or y is None:
                return m.group(0)
            return _rec(m.group(0), x * 100_000 + y * 10_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ.,]){num_tok}\s*trăm\s+([1-9]|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín)\s*(?:nghìn|ngàn|k)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_tram_y_nghin, normalized_text, flags=re.IGNORECASE
        )

        # 5. X trăm nghìn / X trăm ngàn -> X * 100.000 đồng
        def repl_tram_nghin(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 100_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*trăm\s*(?:nghìn|ngàn|k)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_tram_nghin, normalized_text, flags=re.IGNORECASE
        )

        # 6. X trăm rưỡi / X trăm Y (không theo sau bởi đơn vị hàng như cái, bao, lon...)
        def repl_tram_ruoi(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 100_000 + 50_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*trăm\s*rưỡi(?![\wÀ-ỹ])(?!\s*(?:cái|con|bao|thùng|gói|lon|chai|ly|ổ|cuốn))",
            repl_tram_ruoi, normalized_text, flags=re.IGNORECASE
        )

        def repl_tram_y(m):
            x = self._parse_leading_int(m.group(1))
            y = self._parse_leading_int(m.group(2))
            if x is None or y is None or y >= 10:
                return m.group(0)
            return _rec(m.group(0), x * 100_000 + y * 10_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*trăm\s*{num_tok}(?![\wÀ-ỹ])(?!\s*(?:cái|con|bao|thùng|gói|lon|chai|ly|ổ|cuốn|nghìn|ngàn|k|triệu|mươi|muoi|linh|lẻ|le))",
            repl_tram_y, normalized_text, flags=re.IGNORECASE
        )

        # 7. X trăm đứng sau từ ngữ cảnh tiền (giá, đóng tiền, chi, trả, nợ...) và không theo sau bởi đơn vị hàng
        def repl_ctx_tram(m):
            prefix = m.group(1)
            x = self._parse_leading_int(m.group(2))
            if x is None:
                return m.group(0)
            return f"{prefix}{_rec(m.group(2) + ' trăm', x * 100_000)}"

        normalized_text = re.sub(
            rf"({self._MONEY_CONTEXT_VERB}(?:\s+\S+){{0,3}}\s+){num_tok}\s*trăm(?![\wÀ-ỹ])(?!\s*(?:cái|con|bao|thùng|gói|lon|chai|ly|ổ|cuốn|nghìn|ngàn|k|triệu|rưỡi))",
            repl_ctx_tram, normalized_text, flags=re.IGNORECASE
        )

        # 8. X xị -> X * 100.000 đồng; X lít khi đi cùng từ "tiền" -> X * 100.000 đồng
        def repl_xi(m):
            x = self._parse_leading_int(m.group(1))
            if x is None:
                return m.group(0)
            return _rec(m.group(0), x * 100_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*xị(?![\wÀ-ỹ])",
            repl_xi, normalized_text, flags=re.IGNORECASE
        )
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ]){num_tok}\s*lít(?=\s+tiền\b)",
            repl_xi, normalized_text, flags=re.IGNORECASE
        )

        # 9. Xk / X nghìn / X ngàn / X cành (số nguyên hoặc thập phân vd 15.5k)
        def repl_k(m):
            raw_num = m.group(1).replace(",", ".")
            try:
                val = int(round(float(raw_num) * 1000))
            except ValueError:
                return m.group(0)
            return _rec(m.group(0), val)

        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ])(\d+(?:[.,]\d+)?)\s*(?:k|nghìn|ngàn|cành)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_k, normalized_text, flags=re.IGNORECASE
        )

        # 10. Số bằng chữ ghép (vd: "hai mươi lăm nghìn", "mười lăm triệu", "hai mươi triệu")
        # Tránh match cụm có "chục" ("2 chục nghìn", "hai chục nghìn")
        vi_num_word = (
            r"(?:không|một|mốt|hai|ba|bốn|tư|năm|lăm|nhăm|sáu|bảy|bẩy|tám|chín|mười|mươi|trăm|linh|lẻ)"
        )
        vi_num_phrase = rf"(?:{vi_num_word}(?:\s+{vi_num_word}){{0,4}})"

        def repl_vi_tr(m):
            val = parse_vi_number(m.group(1).split())
            if val is None or val <= 0:
                return m.group(0)
            return _rec(m.group(0), val * 1_000_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({vi_num_phrase})\s*(?:triệu|tr)\s*rưỡi(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), parse_vi_number(m.group(1).split()) * 1_000_000 + 500_000)
            if (parse_vi_number(m.group(1).split()) or 0) > 0 else m.group(0),
            normalized_text, flags=re.IGNORECASE
        )
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({vi_num_phrase})\s*(?:triệu|tr)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_vi_tr, normalized_text, flags=re.IGNORECASE
        )

        def repl_vi_k(m):
            val = parse_vi_number(m.group(1).split())
            if val is None or val <= 0:
                return m.group(0)
            return _rec(m.group(0), val * 1_000)

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({vi_num_phrase})\s*(?:k|nghìn|ngàn|cành)\s*rưỡi(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), parse_vi_number(m.group(1).split()) * 1000 + 500)
            if (parse_vi_number(m.group(1).split()) or 0) > 0 else m.group(0),
            normalized_text, flags=re.IGNORECASE
        )
        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({vi_num_phrase})\s*(?:k|nghìn|ngàn|cành)(?:\s*đồng)?(?![\wÀ-ỹ])",
            repl_vi_k, normalized_text, flags=re.IGNORECASE
        )

        # 11. "nửa triệu" -> 500000 đồng
        normalized_text = re.sub(
            r"(?<![\wÀ-ỹ])nửa\s*(?:triệu|tr|củ)(?:\s*đồng)?(?![\wÀ-ỹ])",
            lambda m: _rec(m.group(0), 500_000),
            normalized_text, flags=re.IGNORECASE
        )

        normalized_text = re.sub(r"đồng\s+(?:đồng|nghìn|ngàn)\b", "đồng", normalized_text, flags=re.IGNORECASE)

        # 12. Gộp cụm tiền ghép "X triệu Y nghìn/trăm" đã chuẩn hóa liền kề (vd: "2000000 đồng 500000 đồng" -> "2500000 đồng")
        def _merge_compound_vnd(m):
            hi = int(m.group(1))
            lo = int(m.group(2))
            if hi >= 1_000_000 and hi % 1_000_000 == 0 and 0 < lo < 1_000_000:
                return _rec(m.group(0), hi + lo)
            return m.group(0)

        normalized_text = re.sub(
            r"\b(\d+)\s+đồng\s+(\d+)\s+đồng\b",
            _merge_compound_vnd,
            normalized_text,
            flags=re.IGNORECASE,
        )
        return normalized_text, changes

    _QTY_UNITS = (
        r"(?:ki-lô-gam|ki lô gam|kilogram|kí-lô|ký-lô|kí lô|ký lô|ki lô|kilô|kilo|"
        r"xăng-ti-mét|xăng ti mét|centimet|mi li lít|mi li mét|"
        r"kg|ký|kí|cân|lạng|g|gam|gram|lít|lit|l|ml|yến|tạ|tấn|mét|m|cm|mm|"
        r"bao|thùng|hộp|gói|chai|lon|ly|cốc|chén|ổ|bó|quả|trái|củ|con|cái|chiếc|"
        r"tô|bát|dĩa|đĩa|phần|suất|túi|bịch|vỉ|lốc|két|khay|giỏ|hũ|bình|can|lọ|ống|tuýp|"
        r"viên|cuốn|quyển|cặp|đôi|bộ|cây|tờ|miếng|lát|khúc|nải|buồng|chùm|cọng|bông|hòn|xấp|cuộn|tấm|thanh)"
    )
    _WEIGHT_VOL_UNITS = r"(?:kg|ký|kí|cân|lạng|g|gam|gram|lít|lit|l|ml|yến|tạ|tấn|mét|m)"
    _VI_SUBDIGIT = {
        "mốt": 1, "mot": 1, "1": 1,
        "hai": 2, "2": 2,
        "ba": 3, "3": 3,
        "bốn": 4, "bon": 4, "tư": 4, "tu": 4, "4": 4,
        "năm": 5, "nam": 5, "lăm": 5, "lam": 5, "5": 5,
        "sáu": 6, "sau": 6, "6": 6,
        "bảy": 7, "bẩy": 7, "bay": 7, "7": 7,
        "tám": 8, "tam": 8, "8": 8,
        "chín": 9, "chin": 9, "9": 9,
    }

    def _normalize_spoken_quantities(self, text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa số lượng/trọng lượng nói tự nhiên tiếng Việt:
        - "0,5 kg" -> "0.5 kg"
        - "nửa ký/lít/cân" -> "0.5 kg/l/kg"
        - "3 ký rưỡi" / "ba ký rưỡi" -> "3.5 kg"
        - "1 kí mốt" -> "1.1 kg", "2 kí hai" -> "2.2 kg", "1 kí tư" -> "1.4 kg"
        - "hai chục trứng" -> "20 trứng", "2 tá bút" -> "24 bút"
        - "năm lăm kí gạo" -> "55 kg gạo", "hai lon coca" -> "2 lon coca"
        """
        if not text or not text.strip():
            return text, {}

        normalized_text = text
        changes: Dict[str, str] = {}

        vi_num_word = (
            r"(?:không|một|mốt|hai|ba|bốn|tư|năm|lăm|nhăm|sáu|bảy|bẩy|tám|chín|mười|mươi|trăm|linh|lẻ)"
        )
        vi_num_phrase = rf"(?:{vi_num_word}(?:\s+{vi_num_word}){{0,4}})"
        num_or_word = rf"(?:\d+|{vi_num_phrase})"

        def _parse_int_or_vi(raw: str) -> Optional[int]:
            s = raw.strip()
            if s.isdigit():
                return int(s)
            return parse_vi_number(s.split())

        def _canon_unit(u: str) -> str:
            low = u.lower().strip()
            if low in (
                "ký", "kí", "cân", "kg",
                "kí lô", "ký lô", "ki lô", "kí-lô", "ký-lô",
                "kilô", "kilo", "kilogram", "ki-lô-gam", "ki lô gam",
            ):
                return "kg"
            if low in ("lít", "lit", "l"):
                return "l"
            if low in ("mi li lít", "ml"):
                return "ml"
            if low in ("gam", "gram", "g"):
                return "g"
            if low in ("mét", "m"):
                return "m"
            if low in ("xăng ti mét", "xăng-ti-mét", "centimet", "cm"):
                return "cm"
            if low in ("mi li mét", "mm"):
                return "mm"
            return low

        # 1. Thập phân dùng dấu phẩy (vd: "0,5 kg" -> "0.5 kg", không đụng "1,000,000")
        def repl_comma_dec(m):
            res = f"{m.group(1)}.{m.group(2)}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            r"(?<![\d.,])(\d+),(\d{1,2})(?![\d.,])",
            repl_comma_dec, normalized_text
        )

        # 1b. Thập phân nói chữ: "một chấm 5 kí", "1 phẩy năm cân", "không phẩy năm lạng" -> "1.5 kí", "0.5 lạng"
        dec_part_tok = r"(?:\d{1,2}|không|một|hai|ba|bốn|tư|năm|sáu|bảy|bẩy|tám|chín)"

        def repl_spoken_dec(m):
            left = _parse_int_or_vi(m.group(1))
            if left is None:
                return m.group(0)
            right_raw = m.group(2).strip().lower()
            if right_raw.isdigit():
                right_str = right_raw
            else:
                r_val = _BASE_UNITS.get(right_raw)
                if r_val is None:
                    return m.group(0)
                right_str = str(r_val)
            res = f"{left}.{right_str}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({num_or_word})\s+(?:chấm|phẩy)\s+({dec_part_tok})(?=\s+{self._QTY_UNITS}\b)",
            repl_spoken_dec, normalized_text, flags=re.IGNORECASE
        )

        # 2. "nửa <unit>" -> "0.5 <unit>"
        def repl_nua(m):
            u = _canon_unit(m.group(1))
            res = f"0.5 {u}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])nửa\s+({self._QTY_UNITS})(?![\wÀ-ỹ])",
            repl_nua, normalized_text, flags=re.IGNORECASE
        )

        # 3. "<num> <unit> rưỡi" -> "<num>.5 <unit>"
        def repl_ruoi(m):
            n = _parse_int_or_vi(m.group(1))
            if n is None:
                return m.group(0)
            u = _canon_unit(m.group(2))
            res = f"{n}.5 {u}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({num_or_word})\s+({self._QTY_UNITS})\s+rưỡi(?![\wÀ-ỹ])",
            repl_ruoi, normalized_text, flags=re.IGNORECASE
        )

        # 3b. "<num> ký <d> lạng" -> "<num>.<d> kg" ("2 ký 3 lạng thịt" -> "2.3 kg thịt")
        def repl_ky_lang(m):
            n = _parse_int_or_vi(m.group(1))
            d = self._VI_SUBDIGIT.get(m.group(2).lower().strip())
            if n is None or d is None:
                return m.group(0)
            res = f"{n}.{d} kg"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({num_or_word})\s+(?:kg|ký|kí|cân)\s+(mốt|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín|[1-9])\s+lạng(?![\wÀ-ỹ])",
            repl_ky_lang, normalized_text, flags=re.IGNORECASE
        )

        # 4. "<num> <weight/vol unit> mốt|<1..9>" -> "<num>.<d> <unit>" (vd: "1 kí mốt" -> "1.1 kg", "2 kí hai" -> "2.2 kg")
        sub_tok = r"(?:mốt|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín|[1-9])"

        def repl_subdigit(m):
            n = _parse_int_or_vi(m.group(1))
            d = self._VI_SUBDIGIT.get(m.group(3).lower().strip())
            if n is None or d is None:
                return m.group(0)
            u = _canon_unit(m.group(2))
            res = f"{n}.{d} {u}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({num_or_word})\s+({self._WEIGHT_VOL_UNITS})\s+({sub_tok})(?![\wÀ-ỹ])(?!\s*(?:trăm|nghìn|ngàn|k|triệu|củ|đồng|cái|con|gói|ly|chai|lon|trái|quả|bó))",
            repl_subdigit, normalized_text, flags=re.IGNORECASE
        )

        # 5. "<num> chục" / "<num> tá" (tránh ngữ cảnh tiền: "giá hai chục", "2 chục nghìn", "hai chục tiền rau")
        def repl_chuc_ta(m):
            prefix_ctx = normalized_text[:m.start()]
            # Nếu ngay trước là từ ngữ cảnh tiền (giá/hết/tổng/chi/trả/đóng/nợ/thu/mỗi X), không đổi "chục"
            if re.search(rf"{self._MONEY_CONTEXT_VERB}\s*$", prefix_ctx, flags=re.IGNORECASE):
                return m.group(0)
            n = _parse_int_or_vi(m.group(1))
            if n is None:
                return m.group(0)
            mult = 10 if m.group(2).lower() == "chục" else 12
            res = str(n * mult)
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({num_or_word})\s+(chục|tá)(?![\wÀ-ỹ])(?!\s*(?:nghìn|ngàn|k|triệu|tr|củ|cành|đồng|tiền)(?![\wÀ-ỹ]))",
            repl_chuc_ta, normalized_text, flags=re.IGNORECASE
        )

        # 6. "<vi_num_phrase> <unit>" -> "<int> <unit>" (không đổi "đồng một kg" / "giá một chai" vì "một" ở đây là "per unit")
        def repl_vi_qty(m):
            prefix_ctx = normalized_text[max(0, m.start() - 24):m.start()]
            phrase_low = m.group(1).strip().lower()
            if phrase_low in ("một", "mốt") and re.search(
                r"(?:đồng|nghìn|ngàn|triệu|giá|mỗi|k|chục)\s+$", prefix_ctx, flags=re.IGNORECASE
            ):
                return m.group(0)
            n = parse_vi_number(m.group(1).split())
            if n is None:
                return m.group(0)
            u_raw = m.group(2)
            u = _canon_unit(u_raw)
            res = f"{n} {u}"
            changes[m.group(0)] = res
            return res

        normalized_text = re.sub(
            rf"(?<![\wÀ-ỹ])({vi_num_phrase})\s+({self._QTY_UNITS})(?![\wÀ-ỹ])",
            repl_vi_qty, normalized_text, flags=re.IGNORECASE
        )

        return normalized_text, changes

    _STT_TYPO_RULES: List[Tuple[re.Pattern, str]] = [
        (re.compile(r"(?<![\wÀ-ỹ])0\s*ph[ảa]i\s*5(?![\wÀ-ỹ])", re.IGNORECASE), "0.5"),
        (re.compile(r"(?<![\wÀ-ỹ])kh[oô]ng\s*ph[ảa]i\s*5(?![\wÀ-ỹ])", re.IGNORECASE), "0.5"),
        (re.compile(r"(?<![\wÀ-ỹ])(\d+)\s+5\s*(k[íyý]|kg)(?![\wÀ-ỹ])", re.IGNORECASE), r"\1.5 \2"),
        # Whisper thường nghe 'k' (nghìn) thành 'ca'/'ga'/'ka' sau số >= 10 (vd: 200 ca -> 200k, 90 ga -> 90k)
        (re.compile(r"(?<![\wÀ-ỹ])(\d{2,})\s*(?:ca|ga|ka)(?![\wÀ-ỹ])", re.IGNORECASE), r"\1k"),
        (re.compile(r"(?<![\wÀ-ỹ])(?:truy[ềe]n\s*kho[ảa]n|chu[ộo]c\s*ho[ảa]ng|chu[ẩa]n\s*ho[àa]ng|chu[ồo]ng\s*ho[àa]ng|chuy[êe]n\s*khoa|chuy[ểe]n\s*ho[àa]n|tr[ươ][ờo]ng\s*kho[ảa]ng)(?![\wÀ-ỹ])", re.IGNORECASE), "chuyển khoản"),
        (re.compile(r"(?<![\wÀ-ỹ])mua\s*(?:tri[ệe]u|chi[ềe]u)(?![\wÀ-ỹ])", re.IGNORECASE), "mua chịu"),
        (re.compile(r"(?<![\wÀ-ỹ])b[áa]n\s*(?:tri[ệe]u|chi[ềe]u|chiu)(?![\wÀ-ỹ])", re.IGNORECASE), "bán chịu"),
        (re.compile(r"(?<![\wÀ-ỹ])chu[ộo]t\s*s[ổo](?![\wÀ-ỹ])", re.IGNORECASE), "chốt sổ"),
        (re.compile(r"(?<![\wÀ-ỹ])37\s*h[àa]ng\s*x[óo]m(?![\wÀ-ỹ])", re.IGNORECASE), "bà Bảy hàng xóm"),
        (re.compile(r"(?<![\wÀ-ỹ])s[ưở][ởo]ng\s*may(?![\wÀ-ỹ])", re.IGNORECASE), "xưởng may"),
        (re.compile(r"(?<![\wÀ-ỹ])(\d+)\s+gọi(?![\wÀ-ỹ])", re.IGNORECASE), r"\1 gói"),
        (re.compile(r"(?<![\wÀ-ỹ])(mỗi|từng)\s+gọi(?![\wÀ-ỹ])", re.IGNORECASE), r"\1 gói"),
        (re.compile(r"(?<![\wÀ-ỹ])thu\s+l[ợo](?![\wÀ-ỹ])", re.IGNORECASE), "thu nợ"),
        (re.compile(r"(?<![\wÀ-ỹ])(\d+)\s+l[óo]c(?![\wÀ-ỹ])", re.IGNORECASE), r"\1 lốc"),
        (re.compile(r"(?<![\wÀ-ỹ])(\d+)\s+l[ớo]p\s+s[ữũ]a(?![\wÀ-ỹ])", re.IGNORECASE), r"\1 lốc sữa"),
    ]

    def _normalize_stt_typos(self, text: str) -> Tuple[str, Dict[str, str]]:
        """Sửa các lỗi đồng âm phổ biến từ Whisper STT trước khi chuẩn hóa tiền và số lượng."""
        normalized_text = text
        changes: Dict[str, str] = {}
        for pattern, replacement in self._STT_TYPO_RULES:
            new_text, count = pattern.subn(replacement, normalized_text)
            if count > 0:
                changes[pattern.pattern] = replacement
                normalized_text = new_text
        return normalized_text, changes

    def normalize(self, text: str) -> Tuple[str, Dict[str, str]]:
        """
        Chuẩn hóa câu văn bản một cách thận trọng (conservative):
        0. Sửa lỗi đồng âm Whisper STT phổ biến
        1. Chuẩn hóa an toàn tiền tệ (money expressions)
        2. Chuẩn hóa số lượng/trọng lượng nói tự nhiên (nửa kg, rưỡi, mốt, chục, số chữ)
        3. Chuẩn hóa từ vựng, đơn vị và phương ngữ từ dictionary (tái sử dụng compiled regex)
        """
        if not text or not text.strip():
            return text, {}

        normalized_text = text
        changes_applied: Dict[str, str] = {}

        # 0. Sửa lỗi đồng âm Whisper STT
        normalized_text, stt_changes = self._normalize_stt_typos(normalized_text)
        changes_applied.update(stt_changes)

        # 1. Chuẩn hóa money
        normalized_text, money_changes = self._normalize_money(normalized_text)
        changes_applied.update(money_changes)

        # 2. Chuẩn hóa số lượng / trọng lượng nói tự nhiên
        normalized_text, qty_changes = self._normalize_spoken_quantities(normalized_text)
        changes_applied.update(qty_changes)

        # 2. Áp dụng trực tiếp các compiled patterns đã sắp xếp theo độ dài giảm dần
        for entry, pattern in self._compiled_entries:
            term = entry["term"].strip()
            target_norm = entry["normalized"].strip()

            def replace_fn(match, norm_val=target_norm):
                prefix = match.group(1) if match.lastindex else ""
                original_chunk = match.group(0)
                if not prefix and original_chunk and original_chunk[0].isupper():
                    return norm_val.capitalize()
                return f"{prefix}{norm_val}"

            new_text, count = pattern.subn(replace_fn, normalized_text)
            if count > 0:
                normalized_text = new_text
                changes_applied[term] = target_norm

        normalized_text = re.sub(r"\s+", " ", normalized_text).strip()
        return normalized_text, changes_applied
