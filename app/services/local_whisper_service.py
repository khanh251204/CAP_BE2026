"""
Local Fine-tuned STT Service cho VoiceCashBook.

Hỗ trợ 4 chế độ tải model tự động (ưu tiên theo hiệu năng thực tế):
1. Zipformer INT8 ONNX (`sherpa-onnx`): ưu tiên `zipformer_vi_voicecash_v3_2` (thêm dữ liệu Đà Nẵng – Quảng Nam / Huế
   gán nhãn 2026-12-10), không có thì dùng `zipformer_vi_voicecash_v1` (WER 2.99%, ~120ms trên CPU, 151 MB).
2. CTranslate2 (`faster-whisper`): nếu `LOCAL_STT_MODEL_PATH` chứa `model.bin`.
3. Merged HuggingFace Whisper (`transformers`): nếu `LOCAL_STT_MODEL_PATH` chứa `config.json`.
4. Base HuggingFace Whisper + LoRA Adapter (`transformers` + `peft`).

Thiết kế lazy-load + thread-safe để không làm chậm thời gian khởi động FastAPI.
"""
import logging
import os
import re
import threading
import wave
from typing import List, Optional

from app.configs.settings import settings
from app.services.audio.hallucination import is_speech_hallucination
from app.services.zipformer_tail import TAIL_BLANK_PENALTY, decode_with_tail

logger = logging.getLogger(__name__)

BE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Thứ tự ưu tiên: bản mới nhất có mặt trên máy được dùng. v3_2 (2026-12-11): người nói chưa gặp WER 26% -> ~15%,
# Đà Nẵng – Quảng Nam 31% -> ~18% (đo trên bản v3.1 cùng cách train). Thư mục model nằm ngoài git: máy chủ chưa chép
# v3_2 thì tự dùng v1.
ZIPFORMER_DIR_CANDIDATES = [
    os.path.join(BE_ROOT, "finetune_whisper_turbo", "zipformer_vi_voicecash_v3_2"),
    os.path.join(BE_ROOT, "finetune_whisper_turbo", "zipformer_vi_voicecash_v1"),
]
DEFAULT_ZIPFORMER_DIR = ZIPFORMER_DIR_CANDIDATES[-1]
DEFAULT_CT2_DIR = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_v2_ct2")
DEFAULT_MERGED_DIR = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_v2_merged")
DEFAULT_ADAPTER_DIR = os.path.join(BE_ROOT, "finetune_whisper_turbo", "whisper_turbo_voicecash_lora_v2")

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


def _format_zipformer_output(raw_upper: str) -> str:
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


def _read_wav_mono_16k(file_path: str):
    """Đọc file WAV 16kHz mono (đầu ra chuẩn của AudioPipeline) sang mảng float32 [-1, 1]."""
    import numpy as np

    with wave.open(file_path, "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sampwidth == 2:
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        audio = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if n_channels > 1:
        audio = audio.reshape(-1, n_channels).mean(axis=1)

    if framerate != 16000:
        ratio = 16000.0 / float(framerate)
        new_len = max(1, int(round(len(audio) * ratio)))
        x_old = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
        audio = np.interp(x_new, x_old, audio).astype(np.float32)

    return audio


def _has_zipformer_onnx(dir_path: str) -> bool:
    if not os.path.isdir(dir_path) or not os.path.exists(os.path.join(dir_path, "tokens.txt")):
        return False
    files = os.listdir(dir_path)
    return any(f.startswith("encoder") and f.endswith(".onnx") for f in files)


def _stt_num_threads() -> int:
    """Số luồng CPU cho mỗi lần giải mã Zipformer (env STT_NUM_THREADS, mặc định 2).
    Server 4 nhân còn chạy BE, MySQL, ffmpeg: dùng 2 luồng để không giành hết CPU."""
    try:
        return max(1, int(os.getenv("STT_NUM_THREADS", "2")))
    except ValueError:
        return 2


class LocalWhisperService:
    """Singleton STT service chạy model fine-tune 3 miền local (Zipformer ONNX / Whisper).

    Mỗi lúc chỉ MỘT lần giải mã chạy (`_decode_lock`): trước đây chữ tạm (mỗi 0,5–0,75s, gửi lại
    cả đoạn đã ghi) và lần chốt câu chạy chồng nhau, giành 4 nhân CPU, làm chậm lần chốt câu.
    Chữ tạm gọi với `skip_if_busy=True`: đang bận hoặc có lần chốt câu đang chờ → bỏ qua (trả ""),
    lần sau tự cập nhật. Lần chốt câu luôn xếp hàng chờ, không bị bỏ.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._decode_lock = threading.Lock()
        self._final_waiting = 0
        self._final_waiting_lock = threading.Lock()
        self._loaded = False
        self._backend: Optional[str] = None  # "sherpa_onnx" | "faster_whisper" | "transformers"
        self._model = None
        self._tail_model = None  # Zipformer: lần giải mã thứ hai để đọc bù cuối câu
        self._processor = None
        self._device: str = "cpu"
        self._dtype = None

    def _resolve_model_source(self) -> tuple[str, str]:
        explicit_model = (settings.LOCAL_STT_MODEL_PATH or "").strip()
        explicit_adapter = (settings.LOCAL_STT_ADAPTER_PATH or "").strip()

        if explicit_model:
            if _has_zipformer_onnx(explicit_model):
                return "zipformer", explicit_model
            if os.path.exists(os.path.join(explicit_model, "model.bin")):
                return "ct2", explicit_model
            if os.path.exists(os.path.join(explicit_model, "config.json")):
                return "merged", explicit_model

        if explicit_adapter and os.path.exists(os.path.join(explicit_adapter, "adapter_config.json")):
            return "adapter", explicit_adapter

        for zipformer_dir in ZIPFORMER_DIR_CANDIDATES:
            if _has_zipformer_onnx(zipformer_dir):
                return "zipformer", zipformer_dir
        if os.path.exists(os.path.join(DEFAULT_CT2_DIR, "model.bin")):
            return "ct2", DEFAULT_CT2_DIR
        if os.path.exists(os.path.join(DEFAULT_MERGED_DIR, "config.json")):
            return "merged", DEFAULT_MERGED_DIR
        if os.path.exists(os.path.join(DEFAULT_ADAPTER_DIR, "adapter_config.json")):
            return "adapter", DEFAULT_ADAPTER_DIR

        return "none", ""

    def is_available(self) -> bool:
        if not settings.LOCAL_STT_ENABLED:
            return False
        mode, _ = self._resolve_model_source()
        return mode != "none"

    def get_active_info(self) -> dict:
        mode, path = self._resolve_model_source()
        return {
            "enabled": bool(settings.LOCAL_STT_ENABLED),
            "available": self.is_available(),
            "mode": mode,
            "path": path,
            "backend": self._backend,
            "device": self._device,
            "loaded": self._loaded,
        }

    def preload_in_background(self) -> None:
        """Nạp model ngay khi server khởi động để câu nói đầu tiên không phải chờ. Tắt: STT_PRELOAD=false."""
        # Không xét LOCAL_STT_ENABLED: các API giọng nói luôn gọi model local, kể cả khi cờ này tắt
        if os.getenv("STT_PRELOAD", "true").strip().lower() == "false" or self._resolve_model_source()[0] == "none":
            return

        def _load():
            try:
                self._ensure_loaded()
                logger.info("[STT] Đã nạp sẵn model nhận giọng nói")
            except Exception as e:
                logger.warning(f"[STT] Không nạp sẵn được model, sẽ nạp ở lần dùng đầu: {e}")

        threading.Thread(target=_load, name="stt-preload", daemon=True).start()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return

            mode, path = self._resolve_model_source()
            if mode == "none":
                raise RuntimeError("Không tìm thấy model STT fine-tune local trong finetune_whisper_turbo/.")

            if mode == "zipformer":
                self._load_sherpa_zipformer(path)
            elif mode == "ct2":
                self._load_faster_whisper(path)
            else:
                self._load_transformers(mode, path)

            self._loaded = True

    def _load_sherpa_zipformer(self, model_dir: str) -> None:
        import sherpa_onnx

        files = os.listdir(model_dir)
        enc = next(f for f in files if f.startswith("encoder") and f.endswith(".onnx"))
        dec = next(f for f in files if f.startswith("decoder") and f.endswith(".onnx"))
        joi = next(f for f in files if f.startswith("joiner") and f.endswith(".onnx"))

        logger.info(f"Loading Local Fine-tuned Zipformer (sherpa-onnx INT8) from {model_dir} on CPU")
        common = dict(
            tokens=os.path.join(model_dir, "tokens.txt"),
            encoder=os.path.join(model_dir, enc),
            decoder=os.path.join(model_dir, dec),
            joiner=os.path.join(model_dir, joi),
            num_threads=_stt_num_threads(),
            sample_rate=16000,
            feature_dim=80,
            provider="cpu",
        )
        # greedy_search hay dừng sớm, mất chữ cuối câu; beam search đỡ hơn và chỉ chậm thêm ~15%
        self._model = sherpa_onnx.OfflineRecognizer.from_transducer(
            decoding_method="modified_beam_search", max_active_paths=8, **common
        )
        self._tail_model = sherpa_onnx.OfflineRecognizer.from_transducer(
            decoding_method="greedy_search", blank_penalty=TAIL_BLANK_PENALTY, **common
        )
        self._backend = "sherpa_onnx"
        self._device = "cpu"

    def _load_faster_whisper(self, model_dir: str) -> None:
        from faster_whisper import WhisperModel
        import torch

        req_device = (settings.LOCAL_STT_DEVICE or "auto").strip().lower()
        device = "cuda" if (req_device == "cuda" or (req_device == "auto" and torch.cuda.is_available())) else "cpu"
        req_compute = (settings.LOCAL_STT_COMPUTE_TYPE or "auto").strip().lower()
        compute_type = ("float16" if device == "cuda" else "int8") if req_compute == "auto" else req_compute

        logger.info(f"Loading Local Whisper (faster-whisper CT2) from {model_dir} on {device} ({compute_type})")
        self._model = WhisperModel(model_dir, device=device, compute_type=compute_type)
        self._backend = "faster_whisper"
        self._device = device

    def _load_transformers(self, mode: str, path: str) -> None:
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor

        req_device = (settings.LOCAL_STT_DEVICE or "auto").strip().lower()
        use_cuda = req_device == "cuda" or (req_device == "auto" and torch.cuda.is_available())
        device = "cuda" if use_cuda else "cpu"
        if use_cuda:
            use_bf16 = torch.cuda.get_device_capability(0)[0] >= 8
            dtype = torch.bfloat16 if use_bf16 else torch.float16
        else:
            dtype = torch.float32

        if mode == "merged":
            processor = WhisperProcessor.from_pretrained(path, language="vi", task="transcribe")
            model = WhisperForConditionalGeneration.from_pretrained(path, torch_dtype=dtype).to(device)
        else:
            from peft import PeftModel

            base_id = (settings.LOCAL_STT_BASE_MODEL or "openai/whisper-large-v3-turbo").strip()
            processor = WhisperProcessor.from_pretrained(path, language="vi", task="transcribe")
            base_model = WhisperForConditionalGeneration.from_pretrained(base_id, torch_dtype=dtype)
            model = PeftModel.from_pretrained(base_model, path).merge_and_unload().to(device, dtype=dtype)

        model.eval()
        model.config.use_cache = True
        model.generation_config.language = "vi"
        model.generation_config.task = "transcribe"
        model.generation_config.forced_decoder_ids = None

        self._model = model
        self._processor = processor
        self._backend = "transformers"
        self._device = device
        self._dtype = dtype

    def is_busy(self) -> bool:
        """Đang giải mã hoặc có lần chốt câu đang chờ: chữ tạm nên bỏ qua để nhường CPU."""
        return self._decode_lock.locked() or self._final_waiting > 0

    def _run_decode(self, fn, skip_if_busy: bool):
        """Chạy `fn` khi giữ khoá giải mã. skip_if_busy=True mà đang bận → trả None ngay."""
        if skip_if_busy:
            if self._final_waiting > 0 or not self._decode_lock.acquire(blocking=False):
                return None
        else:
            with self._final_waiting_lock:
                self._final_waiting += 1
            try:
                self._decode_lock.acquire()
            finally:
                with self._final_waiting_lock:
                    self._final_waiting -= 1
        try:
            return fn()
        finally:
            self._decode_lock.release()

    def transcribe_pcm_16k(self, audio_float32, allow_when_disabled: bool = False, skip_if_busy: bool = False) -> str:
        """
        Nhận diện trực tiếp mảng numpy float32 [-1, 1] ở 16kHz mono trong RAM (không cần ghi file tạm),
        dùng cho WebSocket live transcription (pseudo-streaming ~70-150ms/lần).
        """
        import numpy as np

        if audio_float32 is None or len(audio_float32) == 0:
            return ""
        audio = np.asarray(audio_float32, dtype=np.float32)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)

        if not allow_when_disabled and not settings.LOCAL_STT_ENABLED:
            raise RuntimeError("LOCAL_STT_ENABLED đang tắt.")

        self._ensure_loaded()

        if self._backend == "sherpa_onnx":
            raw = self._run_decode(
                lambda: decode_with_tail(self._model, self._tail_model, audio, rescue=not skip_if_busy), skip_if_busy
            )
            if raw is None:
                return ""
            text = _format_zipformer_output(raw)
        else:
            # Fallback cho Whisper/CT2 nếu model active không phải Zipformer
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
                tmp_path = tmp.name
            try:
                pcm16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
                with wave.open(tmp_path, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(pcm16.tobytes())
                return self.transcribe(tmp_path, skip_if_busy=skip_if_busy)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

        if is_speech_hallucination(text):
            return ""
        return text

    def _decode_file(self, file_path: str) -> str:
        """Giải mã một file WAV (gọi trong khoá giải mã)."""
        if self._backend == "sherpa_onnx":
            wav = _read_wav_mono_16k(file_path)
            return _format_zipformer_output(decode_with_tail(self._model, self._tail_model, wav))
        elif self._backend == "faster_whisper":
            segments, _ = self._model.transcribe(
                file_path, language="vi", beam_size=1, temperature=0.0, vad_filter=False
            )
            return " ".join(seg.text.strip() for seg in segments if seg.text).strip()
        else:
            import torch

            wav = _read_wav_mono_16k(file_path)
            inputs = self._processor.feature_extractor(wav, sampling_rate=16000, return_tensors="pt")
            input_features = inputs.input_features.to(self._device, dtype=self._dtype)
            with torch.no_grad():
                gen_ids = self._model.generate(
                    input_features, language="vi", task="transcribe", max_new_tokens=128, num_beams=1
                )
            return self._processor.tokenizer.batch_decode(gen_ids, skip_special_tokens=True)[0].strip()

    def transcribe(self, file_path: str, skip_if_busy: bool = False) -> str:
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Không tìm thấy file: {file_path}")

        self._ensure_loaded()

        text = self._run_decode(lambda: self._decode_file(file_path), skip_if_busy)
        if text is None:
            return ""

        if is_speech_hallucination(text):
            return ""
        return text


local_whisper_service = LocalWhisperService()

__all__ = ["LocalWhisperService", "local_whisper_service"]
