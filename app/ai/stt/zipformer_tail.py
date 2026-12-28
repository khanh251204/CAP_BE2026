"""
Đọc bù đoạn cuối câu mà Zipformer bỏ sót.

Zipformer đôi khi dừng sớm dù người nói chưa dứt câu ("bán ba cân cam sành" -> "bán ba cân"). Khi sau chữ cuối vẫn
còn tiếng nói, lấy thêm chữ từ lần giải mã "khó bỏ chữ" (blank_penalty) của CẢ câu. Phần đã đọc được giữ nguyên, vì
lần giải mã đó hay đọc sai số ("ba" -> "năm"). Đừng cắt riêng đoạn đuôi ra giải mã: thiếu ngữ cảnh, model bịa chữ.
"""
from typing import Sequence

import numpy as np
import webrtcvad

SAMPLE_RATE = 16000
FRAME = 480  # 30 ms
TAIL_BLANK_PENALTY = 2.0
MIN_TAIL_SEC = 0.3       # còn chừng này tiếng nói sau chữ cuối thì mới đọc bù
LAST_WORD_SEC = 0.4      # thời gian để nói xong chữ cuối (mốc của model là lúc bắt đầu chữ)
SAME_WORD_SEC = 0.12     # hai lần giải mã lệch mốc chừng này vẫn là cùng một chữ

_NUMBER_WORDS = set(
    "không một mốt hai ba bốn tư năm lăm nhăm sáu bảy bẩy tám chín mười mươi trăm nghìn ngàn triệu tỷ tỉ "
    "rưỡi rưởi chục nửa phẩy chấm".split()
)


def speech_after(audio, last_ts: float) -> float:
    """Số giây có tiếng nói sau chữ cuối cùng."""
    start = int((last_ts + LAST_WORD_SEC) * SAMPLE_RATE)
    pcm = (np.clip(audio[start:], -1.0, 1.0) * 32767).astype(np.int16)
    vad = webrtcvad.Vad(2)
    voiced = sum(vad.is_speech(pcm[i:i + FRAME].tobytes(), SAMPLE_RATE) for i in range(0, len(pcm) - FRAME + 1, FRAME))
    return voiced * FRAME / SAMPLE_RATE


def append_tail(text: str, last_ts: float, tokens: Sequence[str], timestamps: Sequence[float]) -> str:
    """
    Nối các chữ nằm sau `last_ts` vào `text`. Đuôi có con số thì bỏ cả đuôi: thà thiếu để người dùng nói lại
    còn hơn tự ghi sai số tiền (hay gặp khi người bên cạnh nói chen vào).
    """
    tail = "".join(tok for tok, ts in zip(tokens, timestamps) if ts > last_ts + SAME_WORD_SEC)
    words = tail.replace("\u2581", " ").split()
    if not words or any(w.lower() in _NUMBER_WORDS for w in words):
        return text
    return f"{text.strip()} {' '.join(words)}"


def decode_with_tail(main, tail_model, audio, rescue: bool = True) -> str:
    """Giải mã `audio` (float32, 16 kHz). `rescue=False` cho chữ tạm: bỏ bước đọc bù cho nhanh."""
    result = _decode(main, audio)
    if not rescue or tail_model is None or not result.text.strip() or not result.timestamps:
        return result.text
    last_ts = result.timestamps[-1]
    if speech_after(audio, last_ts) < MIN_TAIL_SEC:
        return result.text
    extra = _decode(tail_model, audio)
    return append_tail(result.text, last_ts, extra.tokens, extra.timestamps)


def _decode(model, audio):
    stream = model.create_stream()
    stream.accept_waveform(SAMPLE_RATE, audio)
    model.decode_stream(stream)
    return stream.result
