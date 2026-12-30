"""Số đo STT của câu nói trực tiếp trên web (chỉ đọc)."""
from typing import Any, Optional


def live_stt_ms(timing: Any) -> Optional[float]:
    """
    Câu nói trực tiếp trên web nhận diện ngay trong lúc nói nên không có bước STT riêng (stt_ms trống):
    dùng thời gian app chờ từ lúc bấm dừng tới khi có chữ. None nếu đã có số STT riêng hoặc app không gửi số.
    """
    if not isinstance(timing, dict) or timing.get("stt_ms") is not None or timing.get("stt_s") is not None:
        return None
    client = timing.get("client")
    try:
        wait = float(client.get("stop_to_text_ms")) if isinstance(client, dict) else 0.0
    except (TypeError, ValueError):
        return None
    return wait if wait > 0 else None
