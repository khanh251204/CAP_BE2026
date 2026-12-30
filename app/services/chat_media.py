"""
Tệp ảnh / video của tin nhắn.

Bản lâu dài nằm trên điện thoại. Máy chủ chỉ giữ KEEP_DAYS ngày để người nhận kịp tải rồi xóa.
Thư mục tách khỏi data_lake: tệp riêng tư, không được lẫn vào dữ liệu huấn luyện.
"""
import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Optional

from fastapi import HTTPException, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image

logger = logging.getLogger(__name__)

KEEP_DAYS = 7
MB = 1024 * 1024
MAX_IMAGE_BYTES = 10 * MB
MAX_VIDEO_BYTES = 30 * MB
MAX_VIDEO_SECONDS = 30
# Máy quay dừng trễ một chút so với mức đã đặt
VIDEO_SLACK_SECONDS = 1
MAX_PIXELS = 40_000_000
SWEEP_SECONDS = 3600
IMAGE_TYPES = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "WEBP": ("image/webp", ".webp")}

UNREADABLE = "Tệp này không đọc được. Bạn chọn ảnh hoặc video khác nhé."


@dataclass(frozen=True)
class Media:
    kind: str
    file_name: str
    mime: str
    size: int
    width: Optional[int] = None
    height: Optional[int] = None
    duration_ms: Optional[int] = None


def media_dir() -> Path:
    path = Path(os.getenv("CHAT_MEDIA_PATH", "chat_media")).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def path_of(file_name: str) -> Path:
    return media_dir() / file_name


def discard(file_name: str) -> None:
    path_of(file_name).unlink(missing_ok=True)


def _bad(message: str, code: int = status.HTTP_422_UNPROCESSABLE_ENTITY) -> HTTPException:
    return HTTPException(code, message)


def store(source: BinaryIO) -> Media:
    """Nhận dạng theo nội dung tệp, không tin tên hay loại do app khai."""
    head = source.read(16)
    is_video = head[4:8] == b"ftyp" and head[8:12] not in (b"heic", b"heix", b"mif1", b"msf1", b"avif")
    limit = MAX_VIDEO_BYTES if is_video else MAX_IMAGE_BYTES
    temp = path_of(f"{uuid.uuid4().hex}.part")
    try:
        size = len(head)
        with temp.open("wb") as out:
            out.write(head)
            while chunk := source.read(MB):
                size += len(chunk)
                if size > limit:
                    what = "Video" if is_video else "Ảnh"
                    raise _bad(f"{what} nặng quá {limit // MB} MB. Bạn chọn tệp nhẹ hơn nhé.", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
                out.write(chunk)
        media = _video(temp, size) if is_video else _image(temp, size)
        temp.replace(path_of(media.file_name))
        return media
    finally:
        temp.unlink(missing_ok=True)


def _image(path: Path, size: int) -> Media:
    try:
        with Image.open(path, formats=list(IMAGE_TYPES)) as img:
            mime, ext = IMAGE_TYPES[img.format]
            width, height = img.size
            if width * height > MAX_PIXELS:
                raise ValueError("ảnh quá lớn")
            turned = img.getexif().get(0x0112) in (5, 6, 7, 8)
            img.verify()
    except Exception as e:  # noqa: BLE001  Pillow ném nhiều loại lỗi với tệp hỏng
        raise _bad(UNREADABLE) from e
    if turned:
        width, height = height, width
    return Media("image", uuid.uuid4().hex + ext, mime, size, width, height)


def _video(path: Path, size: int) -> Media:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        logger.error("[Chat] Máy chủ thiếu ffprobe, không kiểm được video")
        raise _bad("Máy chủ chưa nhận được video. Bạn gửi ảnh nhé.", status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-select_streams", "v:0",
             "-show_entries", "format=duration:stream=width,height:stream_side_data=rotation", "-of", "json", str(path)],
            capture_output=True, timeout=15, check=True, stdin=subprocess.DEVNULL).stdout
        info = json.loads(out)
        stream, seconds = info["streams"][0], float(info["format"]["duration"])
        width, height = int(stream["width"]), int(stream["height"])
        if not (0 < seconds < 86400 and width > 0 and height > 0):
            raise ValueError("video rỗng")
        rotation = next((abs(int(d["rotation"])) for d in stream.get("side_data_list", []) if "rotation" in d), 0)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise _bad(UNREADABLE) from e
    if seconds > MAX_VIDEO_SECONDS + VIDEO_SLACK_SECONDS:
        raise _bad(f"Video dài quá {MAX_VIDEO_SECONDS} giây. Bạn cắt ngắn rồi gửi lại nhé.")
    if rotation % 180 == 90:
        width, height = height, width
    return Media("video", uuid.uuid4().hex + ".mp4", "video/mp4", size, width, height, int(seconds * 1000))


def sweep() -> int:
    """Xóa tệp quá hạn. Nhiều worker cùng chạy cũng không sao."""
    oldest, removed = time.time() - KEEP_DAYS * 86400, 0
    for path in media_dir().iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < oldest:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            pass
    return removed


async def sweep_forever() -> None:
    while True:
        try:
            await run_in_threadpool(sweep)
        except Exception as e:  # noqa: BLE001
            logger.warning("[Chat] Chưa dọn được tệp cũ: %s", type(e).__name__)
        await asyncio.sleep(SWEEP_SECONDS)
