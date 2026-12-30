import io
from typing import Dict, Any, Optional
import cloudinary.uploader
from app.configs.cloudinary_config import CLOUDINARY_NAME


def upload_image(file_bytes: bytes, filename: str, folder: str) -> Dict[str, Any]:
    """Tải 1 ảnh lên Cloudinary, thu nhỏ còn tối đa 1600x1600 (ảnh chụp màn hình vẫn đọc được chữ)."""
    if not CLOUDINARY_NAME:
        raise RuntimeError("Chưa cấu hình tài khoản Cloudinary trên máy chủ.")
    file_obj = io.BytesIO(file_bytes)
    file_obj.name = filename
    result = cloudinary.uploader.upload(
        file_obj,
        resource_type="image",
        folder=folder,
        transformation=[{"width": 1600, "height": 1600, "crop": "limit", "quality": "auto", "fetch_format": "auto"}],
    )
    return {"secure_url": result.get("secure_url"), "url": result.get("url"), "public_id": result.get("public_id")}


def upload_voice_audio(
    file_bytes: bytes,
    filename: str = "voice.wav",
    folder: str = "voice_cashbook/audio"
) -> Dict[str, Any]:
    """
    Tải file audio lên Cloudinary dưới resource_type='video' (Cloudinary quản lý audio qua video player / processor).
    Trả về dict chứa secure_url, duration, public_id, format, bytes.
    """
    file_obj = io.BytesIO(file_bytes)
    file_obj.name = filename

    upload_result = cloudinary.uploader.upload(
        file_obj,
        resource_type="auto",
        folder=folder,
        overwrite=True
    )

    return {
        "secure_url": upload_result.get("secure_url"),
        "url": upload_result.get("url"),
        "duration": upload_result.get("duration"),
        "public_id": upload_result.get("public_id"),
        "format": upload_result.get("format"),
        "bytes": upload_result.get("bytes"),
    }
