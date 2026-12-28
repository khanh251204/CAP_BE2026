import re
from typing import Optional

# Các cụm từ và từ khóa ảo giác phổ biến của Whisper khi gặp im lặng hoặc tạp âm
WHISPER_HALLUCINATION_PATTERNS = [
    r"ghiền\s+mì\s+gõ",
    r"ghien\s+mi\s+go",
    r"subcribe",
    r"subscribe",
    r"đăng\s+ký\s+kênh",
    r"dang\s+ky\s+kenh",
    r"nhớ\s+đăng\s+ký",
    r"ủng\s+hộ\s+kênh",
    r"kênh\s+của\s+mình",
    r"like\s+và\s+subscribe",
    r"like\s+and\s+subscribe",
    r"like,\s*share",
    r"hãy\s+(?:like|subscribe|subcribe|chia\s+sẻ|bấm\s+chuông|nhấn\s+chuông)",
    r"cảm\s+ơn\s+(?:các\s+bạn|quý\s+vị|mọi\s+người)\s+(?:đã\s+theo\s+dõi|đã\s+xem)",
    r"cảm\s+ơn\s+(?:đã\s+theo\s+dõi|đã\s+xem|đã\s+lắng\s+nghe)",
    r"hẹn\s+gặp\s+lại\s+(?:các\s+bạn|quý\s+vị|trong\s+video)",
    r"chúc\s+các\s+bạn\s+(?:xem\s+video\s+vui\s+vẻ|vui\s+vẻ)",
    r"video\s+tiếp\s+theo",
    r"xem\s+video\s+tiếp\s+theo",
    r"subtitles?\s+by",
    r"transcribed\s+by",
    r"amara\.org",
    r"phụ\s+đề\s+bởi",
    r"bản\s+dịch\s+bởi",
    # Không chặn riêng "mì gõ", "bấm chuông": đó là món / hàng có thật ("bán 2 tô mì gõ")
    r"(?:nhấn|bấm)\s+chuông\s+(?:để|thông\s+báo|đăng\s+ký|nhận)",
]

COMPILED_PATTERNS = [re.compile(p, re.IGNORECASE) for p in WHISPER_HALLUCINATION_PATTERNS]
# Phát hiện lỗi lặp vô hạn của Whisper (cùng 1 từ/cụm ngắn lặp >= 4 lần liên tiếp)
_REPETITION_LOOP_RE = re.compile(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){3,}\b", re.IGNORECASE)


def is_speech_hallucination(text: Optional[str]) -> bool:
    """
    Kiểm tra xem chuỗi văn bản nhận diện được từ STT có phải là:
    1. Chuỗi rỗng hoặc chỉ chứa khoảng trắng, dấu câu.
    2. Ảo giác kinh điển của Whisper (ví dụ: 'Hãy subcribe cho kênh GHiền mì gõ').
    3. Lỗi lặp từ liên tiếp (repetition loop) hoặc không chứa ký tự chữ/số.
    """
    if not text:
        return True

    clean = text.strip()
    if not clean:
        return True

    # Loại bỏ dấu câu
    clean_no_punct = re.sub(r"[.,?!:;…\-~\"'()\[\]{}]+", " ", clean).strip()
    clean_no_punct = re.sub(r"\s+", " ", clean_no_punct)

    # Nếu độ dài quá ngắn không thể cấu thành câu giao dịch hoặc không có chữ/số
    if len(clean_no_punct) < 2 or not re.search(r"[\wÀ-ỹ]", clean_no_punct):
        return True

    clean_lower = clean_no_punct.lower()

    if _REPETITION_LOOP_RE.search(clean_lower):
        return True

    for pattern in COMPILED_PATTERNS:
        if pattern.search(clean_lower):
            return True

    return False
