import io
import re
from typing import Dict, Any, Optional
from urllib.parse import urlparse
import cloudinary.uploader
from app.configs.cloudinary_config import CLOUDINARY_NAME


def extract_cloudinary_public_id(url: str) -> Optional[str]:
    """
    Trích xuất public_id từ Cloudinary URL, ví dụ:
    https://res.cloudinary.com/<cloud>/video/upload/v1700000/voice_cashbook/audio/abc.wav
    -> voice_cashbook/audio/abc
    """
    if not url or "cloudinary.com" not in url:
        return None
    try:
        parsed = urlparse(url)
        path = parsed.path or ""
        # Tìm đoạn sau /upload/
        marker = "/upload/"
        idx = path.find(marker)
        if idx == -1:
            return None
        rest = path[idx + len(marker):].lstrip("/")
        # Bỏ version prefix v123456789/ nếu có
        rest = re.sub(r"^v\d+/", "", rest)
        # Bỏ phần đuôi mở rộng (.wav, .mp3, .m4a, .webm...)
        public_id = re.sub(r"\.[a-zA-Z0-9]+$", "", rest)
        return public_id or None
    except Exception:
        return None


def delete_voice_audio_by_url(audio_url: str) -> Dict[str, Any]:
    """
    Xóa file audio trên Cloudinary từ secure_url/url để tiết kiệm dung lượng lưu trữ.
    Thử resource_type='video' (Cloudinary lưu audio dưới dạng video), fallback sang 'raw'.
    """
    public_id = extract_cloudinary_public_id(audio_url)
    if not public_id:
        return {
            "success": False,
            "skipped": True,
            "reason": "URL không phải Cloudinary hợp lệ",
            "public_id": None,
        }

    if not CLOUDINARY_NAME:
        return {
            "success": False,
            "skipped": True,
            "reason": "Chưa cấu hình CLOUDINARY_NAME",
            "public_id": public_id,
        }

    try:
        res = cloudinary.uploader.destroy(public_id, resource_type="video", invalidate=True)
        result_status = res.get("result") if isinstance(res, dict) else None
        if result_status == "not found":
            res_raw = cloudinary.uploader.destroy(public_id, resource_type="raw", invalidate=True)
            raw_status = res_raw.get("result") if isinstance(res_raw, dict) else None
            if raw_status == "ok":
                return {"success": True, "result": "ok", "resource_type": "raw", "public_id": public_id}
            # Đã không tồn tại trên Cloudinary cũng coi như đã dọn sạch
            return {"success": True, "result": "not found", "resource_type": "video", "public_id": public_id}

        return {
            "success": result_status == "ok",
            "result": result_status,
            "resource_type": "video",
            "public_id": public_id,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "public_id": public_id,
        }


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
        overwrite=True,
        timeout=60,  # mạng treo thì báo lỗi để hàng đợi thử lại
    )

    return {
        "secure_url": upload_result.get("secure_url"),
        "url": upload_result.get("url"),
        "duration": upload_result.get("duration"),
        "public_id": upload_result.get("public_id"),
        "format": upload_result.get("format"),
        "bytes": upload_result.get("bytes"),
    }


def upload_product_image(
    file_bytes: bytes,
    filename: str = "product.jpg",
    folder: str = "voice_cashbook/products",
) -> Dict[str, Any]:
    """
    Tải ảnh sản phẩm lên Cloudinary (resource_type='image', tự tối ưu kích thước tối đa 800x800).
    """
    if not CLOUDINARY_NAME:
        raise RuntimeError("Chưa cấu hình tài khoản Cloudinary trên máy chủ.")

    file_obj = io.BytesIO(file_bytes)
    file_obj.name = filename

    upload_result = cloudinary.uploader.upload(
        file_obj,
        resource_type="image",
        folder=folder,
        overwrite=True,
        transformation=[
            {"width": 800, "height": 800, "crop": "limit", "quality": "auto", "fetch_format": "auto"}
        ],
    )
    return {
        "secure_url": upload_result.get("secure_url"),
        "url": upload_result.get("url"),
        "public_id": upload_result.get("public_id"),
        "format": upload_result.get("format"),
        "bytes": upload_result.get("bytes"),
    }


def delete_product_image_by_url(image_url: Optional[str]) -> Dict[str, Any]:
    """
    Xóa ảnh sản phẩm trên Cloudinary từ URL (nếu URL thuộc Cloudinary).
    Không ném ngoại lệ để tránh làm hỏng luồng cập nhật / xóa sản phẩm trong DB.
    """
    public_id = extract_cloudinary_public_id(image_url or "")
    if not public_id or not CLOUDINARY_NAME:
        return {"success": False, "skipped": True, "public_id": public_id}
    try:
        res = cloudinary.uploader.destroy(public_id, resource_type="image", invalidate=True)
        status_str = res.get("result") if isinstance(res, dict) else None
        return {
            "success": status_str in ("ok", "not found"),
            "result": status_str,
            "public_id": public_id,
        }
    except Exception as e:
        return {"success": False, "error": str(e), "public_id": public_id}
