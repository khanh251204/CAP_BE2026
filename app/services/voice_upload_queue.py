"""
Hàng đợi tải ghi âm lên Cloudinary, nằm trên ổ đĩa nên BE khởi động lại không mất file.

- queue/<voice_id>__<mã>.<đuôi>: chờ tải. Tải xong thì gắn link vào Voice_Record rồi xoá file; lỗi thì thử lại.
- clips/<user_id>__<mã>.wav: câu nói trực tiếp (WebSocket) chưa gắn bản ghi. App gửi lại mã trong /agent/messages
  thì ghép và chuyển sang queue; không ai nhận thì tự xoá sau CLIP_TTL_S.

BE chạy nhiều tiến trình dùng chung thư mục: chỉ tiến trình giữ khóa worker.lock mới tải. Tiến trình đó tắt hoặc
chết thì hệ điều hành tự nhả khóa, tiến trình khác làm tiếp.
Tác vụ nền chỉ chạy khi app khởi động (lifespan), nên test không tải gì lên Cloudinary thật.
"""
import io
import logging
import os
import re
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Iterable, List, Optional

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
POLL_S = 5                      # tiến trình khác vừa xếp file thì chờ tối đa chừng này
CLIP_TTL_S = 30 * 60
GIVE_UP_S = 3 * 24 * 3600
RETRY_DELAYS_S = (30, 120, 600, 1800)
MAX_CLIPS = 10

_CLIP_ID = re.compile(r"^[0-9a-f]{32}$")
_JOB_NAME = re.compile(r"^(\d+)__([0-9a-f]{32})(\.[a-z0-9]{1,5})$")


def _root() -> Path:
    default = Path(__file__).resolve().parents[2] / "runtime" / "voice_queue"
    return Path(os.getenv("VOICE_QUEUE_DIR") or default)


def _dir(name: str) -> Path:
    path = _root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, data: bytes) -> None:
    """Ghi ra .part rồi đổi tên, để tác vụ tải không đọc phải file dở."""
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


def enqueue(audio: bytes, filename: str, voice_id: Optional[int]) -> bool:
    """Xếp một file ghi âm vào hàng đợi. Lỗi chỉ ghi log, không chặn người dùng."""
    if not audio or not voice_id:
        return False
    ext = os.path.splitext(filename or "")[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,5}", ext):
        ext = ".wav"
    try:
        _write(_dir("queue") / f"{int(voice_id)}__{uuid.uuid4().hex}{ext}", audio)
    except OSError as exc:
        logger.warning("[VoiceQueue] Không lưu được ghi âm của phiên %s: %s", voice_id, exc)
        return False
    VoiceUploadWorker.wake()
    return True


def _to_wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)
    return out.getvalue()


def save_live_clip(user_id: int, pcm: bytes) -> Optional[str]:
    """Giữ tạm âm thanh (PCM 16-bit mono 16kHz) của một câu nói trực tiếp, trả mã để app gửi lại."""
    clip_id = uuid.uuid4().hex
    try:
        _write(_dir("clips") / f"{int(user_id)}__{clip_id}.wav", _to_wav(pcm))
        return clip_id
    except OSError as exc:
        logger.warning("[VoiceQueue] Không giữ được âm thanh câu nói trực tiếp: %s", exc)
        return None


def attach_live_clips(user_id: int, clip_ids: Iterable[str], voice_id: int) -> bool:
    """Ghép các đoạn của một câu (đúng thứ tự) và xếp vào hàng đợi. Chỉ nhận đoạn của chính người dùng."""
    paths: List[Path] = []
    pcm = bytearray()
    try:
        folder = _dir("clips")
        for clip_id in list(dict.fromkeys(clip_ids))[:MAX_CLIPS]:
            if not isinstance(clip_id, str) or not _CLIP_ID.match(clip_id):
                continue
            path = folder / f"{int(user_id)}__{clip_id}.wav"
            if not path.is_file():
                continue
            with wave.open(str(path), "rb") as wav:
                pcm.extend(wav.readframes(wav.getnframes()))
            paths.append(path)
        if not pcm or not enqueue(_to_wav(bytes(pcm)), "voice.wav", voice_id):
            return False
        for path in paths:
            path.unlink(missing_ok=True)
        return True
    except Exception as exc:
        logger.warning("[VoiceQueue] Không gắn được âm thanh vào phiên %s: %s", voice_id, exc)
        return False


def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class VoiceUploadWorker:
    """Một luồng nền mỗi tiến trình, tải lần lượt từng file."""

    _thread: Optional[threading.Thread] = None
    _stop = threading.Event()
    _wake = threading.Event()
    _failures: dict = {}   # tên file -> (số lần lỗi, thời điểm được thử lại)
    _uploaded: dict = {}   # tên file -> link đã tải xong nhưng chưa ghi được DB, để không tải lại

    @classmethod
    def start(cls) -> None:
        if cls._thread and cls._thread.is_alive():
            return
        cls._stop.clear()
        cls._thread = threading.Thread(target=cls._loop, name="voice-upload", daemon=True)
        cls._thread.start()

    @classmethod
    def stop(cls) -> None:
        cls._stop.set()
        cls._wake.set()

    @classmethod
    def wake(cls) -> None:
        cls._wake.set()

    @classmethod
    def _loop(cls) -> None:
        handle, leader = None, False
        try:
            while not cls._stop.is_set():
                cls._wake.clear()
                try:
                    if handle is None:
                        _root().mkdir(parents=True, exist_ok=True)
                        handle = open(_root() / "worker.lock", "a+b")
                    leader = leader or _try_lock(handle)
                    if leader:
                        cls.run_once()
                except Exception as exc:
                    logger.warning("[VoiceQueue] Lỗi chạy hàng đợi: %s", exc)
                cls._wake.wait(POLL_S)
        finally:
            if handle is not None:
                handle.close()

    @classmethod
    def run_once(cls) -> int:
        """Tải các file đến lượt, dọn file cũ. Trả về số file đã tải xong."""
        folder = _dir("queue")
        now = time.time()
        cls._sweep(folder, now)
        done = 0
        jobs = []
        for path in folder.iterdir():
            if _JOB_NAME.match(path.name):
                try:
                    jobs.append((path.stat().st_mtime, path))
                except OSError:
                    continue
        for created, path in sorted(jobs):
            if cls._stop.is_set():
                break
            if cls._failures.get(path.name, (0, 0))[1] > time.time():
                continue
            done += cls._process(path, created)
        return done

    @classmethod
    def _process(cls, path: Path, created: float) -> int:
        name = path.name
        voice_id = int(_JOB_NAME.match(name).group(1))
        try:
            from app.services.voice_record_service import set_voice_record_audio_path, voice_record_exists

            if not voice_record_exists(voice_id):
                logger.info("[VoiceQueue] Phiên %s không còn, bỏ file ghi âm.", voice_id)
                cls._finish(path)
                return 0
            url = cls._uploaded.get(name)
            if not url:
                from app.services.cloudinary_service import upload_voice_audio

                result = upload_voice_audio(path.read_bytes(), f"voice{path.suffix}")
                url = result.get("secure_url") or result.get("url")
                if not url:
                    raise RuntimeError("Cloudinary không trả về link")
                cls._uploaded[name] = url
            set_voice_record_audio_path(voice_id, url)
            cls._finish(path)
            return 1
        except Exception as exc:
            if time.time() - created > GIVE_UP_S:
                logger.error("[VoiceQueue] Bỏ ghi âm của phiên %s sau nhiều lần lỗi: %s", voice_id, exc)
                cls._finish(path)
                return 0
            count = cls._failures.get(name, (0, 0))[0] + 1
            delay = RETRY_DELAYS_S[min(count, len(RETRY_DELAYS_S)) - 1]
            cls._failures[name] = (count, time.time() + delay)
            logger.warning("[VoiceQueue] Tải ghi âm phiên %s lỗi lần %s, thử lại sau %ss: %s", voice_id, count, delay, exc)
            return 0

    @classmethod
    def _finish(cls, path: Path) -> None:
        path.unlink(missing_ok=True)
        cls._failures.pop(path.name, None)
        cls._uploaded.pop(path.name, None)

    @classmethod
    def _sweep(cls, folder: Path, now: float) -> None:
        for path in [*_dir("clips").iterdir(), *folder.glob("*.part")]:
            try:
                if now - path.stat().st_mtime > CLIP_TTL_S:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
