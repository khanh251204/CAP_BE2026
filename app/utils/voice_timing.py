"""
Thời gian xử lý một câu nói, lưu trong VoiceRecord.llm_output["_pipeline_timing"] (không thêm cột DB).

- stt_ms: tiền xử lý âm thanh + nhận giọng nói.
- stt_request_ms: cả yêu cầu /speech/transcriptions (thêm tải file ghi âm và lưu bản ghi).
- nlp_ms: Agent.run của /agent/messages.
- total_ms = stt_request_ms + nlp_ms: phần server người dùng phải chờ.
"""
from typing import Any, Dict, Optional, Tuple

KEY = "_pipeline_timing"


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


def get_timing(llm_data: Any) -> Dict[str, Any]:
    timing = llm_data.get(KEY) if isinstance(llm_data, dict) else None
    return timing if isinstance(timing, dict) else {}


def with_stt_timing(stt_s: float, request_s: float, upload_s: float, stt_meta: dict) -> dict:
    """llm_output lưu DB sau bước STT: mới có số đo và model STT, chưa có kết quả AI."""
    return {
        KEY: {"stt_ms": _ms(stt_s), "stt_request_ms": _ms(request_s), "upload_ms": _ms(upload_s)},
        "_ai_metadata": {"stt": stt_meta},
    }


def with_agent_timing(
    previous: Any, previous_time_s: Optional[float], llm_output: Any, nlp_s: float, route_s: float, steps: Optional[dict]
) -> Tuple[Any, Optional[float]]:
    """
    Gắn số đo của lần phân tích vào llm_output mới, giữ số đo + tên model STT của bước trước.
    Trả (llm_output, tổng giây). Phân tích lại cùng câu thì thay nlp cũ, không cộng dồn.
    """
    if not isinstance(llm_output, dict):
        return llm_output, previous_time_s
    old = get_timing(previous)
    request_ms = old.get("stt_request_ms")
    if request_ms is None and previous_time_s is not None and "nlp_ms" not in old:
        request_ms = _ms(previous_time_s)  # câu đã qua STT trước khi có phần đo này
    total_ms = (request_ms or 0) + _ms(nlp_s)
    timing = {
        **old,
        "stt_request_ms": request_ms,
        "nlp_ms": _ms(nlp_s),
        "route_ms": _ms(route_s),
        "total_ms": total_ms,
    }
    if steps:
        timing["steps"] = dict(steps)
    data = {**llm_output, KEY: timing}
    stt_meta = (previous.get("_ai_metadata") or {}).get("stt") if isinstance(previous, dict) else None
    if stt_meta:
        data["_ai_metadata"] = {**(data.get("_ai_metadata") or {}), "stt": stt_meta}
    return data, round(total_ms / 1000.0, 3)


def split_times(llm_data: Any) -> Dict[str, Any]:
    """Các trường thời gian cho màn Admin; câu cũ chưa có số đo thì để trống, không đoán."""
    timing = get_timing(llm_data)
    stt, nlp, total = timing.get("stt_ms"), timing.get("nlp_ms"), timing.get("total_ms")
    other = max(0, total - stt - nlp) if None not in (stt, nlp, total) else None
    return {
        "stt_time_s": round(stt / 1000.0, 3) if stt is not None else None,
        "nlp_time_s": round(nlp / 1000.0, 3) if nlp is not None else None,
        "stt_time_ms": stt,
        "nlp_time_ms": nlp,
        "other_time_ms": other,
    }


def stt_model_name(llm_data: Any) -> Optional[str]:
    """Tên model STT; câu cũ luôn bị ghi Groq Whisper dù chạy Zipformer nên chỉ tin câu có số đo."""
    if not get_timing(llm_data).get("stt_ms"):
        return None
    stt = (llm_data.get("_ai_metadata") or {}).get("stt") or {}
    return " · ".join(str(stt[k]) for k in ("provider", "model") if stt.get(k)) or None
