"""
Đánh giá / góp ý:
- POST /feedback: người dùng app gửi đánh giá (cần quyền feedback:create). Người gửi là đúng người đang đăng nhập,
  nhân viên gửi thì ghi tên nhân viên, không ghi tên chủ cửa hàng
- /admin/feedback: Admin xem thống kê, danh sách, chi tiết, đổi trạng thái / ghi chú, xóa
"""
import asyncio
import logging
import os
from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id, require_admin_area, require_permission
from app.services import feedback_service as svc
from app.services.cloudinary_service import upload_image

logger = logging.getLogger(__name__)

Category = Literal["BUG", "FEATURE", "AI_VOICE", "UX", "OTHER"]
Status = Literal["NEW", "IN_PROGRESS", "RESOLVED", "CLOSED"]


class FeedbackCreateRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    category: Category = "OTHER"
    title: Optional[str] = Field(None, max_length=150)
    message: str = Field(..., min_length=1, max_length=5000)
    contact: Optional[str] = Field(None, max_length=150)
    # Link hình đã tải lên qua POST /feedback/upload-image (tối đa 3)
    image_urls: Optional[List[str]] = Field(None, max_length=svc.MAX_IMAGES)


class FeedbackUpdateRequest(BaseModel):
    status: Optional[Status] = None
    admin_note: Optional[str] = Field(None, max_length=5000)


feedback_router = APIRouter(prefix="/feedback", tags=["Feedback"])


_ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/heic", "image/heif"}
_ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB


@feedback_router.post(
    "/upload-image",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("feedback:create"))],
)
async def upload_feedback_image(
    file: UploadFile = File(...),
    user_id: int = Depends(get_actor_user_id),
):
    """Tải 1 hình góp ý lên Cloudinary, trả link để gửi kèm POST /feedback (image_urls)."""
    filename = file.filename or "feedback.jpg"
    ext = os.path.splitext(filename)[1].lower()
    ctype = (file.content_type or "").lower()
    if ctype not in _ALLOWED_IMAGE_TYPES and ext not in _ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Định dạng ảnh không hợp lệ. Vui lòng chọn ảnh JPG, PNG, WEBP hoặc HEIC.")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File ảnh trống")
    if len(content) > _MAX_IMAGE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Kích thước ảnh tối đa 10MB")

    try:
        uploaded = await asyncio.to_thread(
            upload_image, content, filename, f"voice_cashbook/feedback/u_{user_id}",
        )
    except Exception:
        logger.exception("Lỗi tải hình góp ý lên Cloudinary (user_id=%s)", user_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="Không tải được hình lên. Vui lòng thử lại.")
    return {"success": True, "url": uploaded.get("secure_url") or uploaded.get("url")}


@feedback_router.post(
    "",
    dependencies=[Depends(require_permission("feedback:create"))],
)
def submit_feedback(
    payload: FeedbackCreateRequest,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_actor_user_id),
):
    row = svc.create_feedback(db, user_id, **payload.model_dump())
    return {"success": True, "message": "Cảm ơn bạn đã góp ý", "data": svc.serialize_feedback(row)}


router = APIRouter(
    prefix="/admin/feedback",
    tags=["Admin Feedback"],
    dependencies=[Depends(require_admin_area)],
)
_read_perm = Depends(require_permission("admin_feedback:read"))
_manage_perm = Depends(require_permission("admin_feedback:manage"))


@router.get("/stats", dependencies=[_read_perm])
def admin_feedback_stats(db: Session = Depends(get_db)):
    return {"success": True, "data": svc.get_feedback_stats(db)}


@router.get("", dependencies=[_read_perm])
def admin_list_feedback(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    category: Optional[str] = Query(None),
    rating: Optional[int] = Query(None, ge=1, le=5),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    db: Session = Depends(get_db),
):
    data = svc.list_feedback(db, page=page, limit=limit, search=search, status_=status_filter,
                             category=category, rating=rating, date_from=date_from, date_to=date_to)
    return {"success": True, "data": data["items"], "pagination": data["pagination"]}


@router.get("/{feedback_id}", dependencies=[_read_perm])
def admin_get_feedback(feedback_id: int, db: Session = Depends(get_db)):
    return {"success": True, "data": svc.get_feedback_detail(db, feedback_id)}


@router.patch("/{feedback_id}", dependencies=[_manage_perm])
def admin_update_feedback(
    feedback_id: int,
    payload: FeedbackUpdateRequest,
    db: Session = Depends(get_db),
    admin_id: int = Depends(get_actor_user_id),
):
    data = svc.update_feedback(db, feedback_id, admin_id, status_=payload.status, admin_note=payload.admin_note)
    return {"success": True, "message": "Đã cập nhật đánh giá", "data": data}


@router.delete("/{feedback_id}", dependencies=[_manage_perm])
def admin_delete_feedback(feedback_id: int, db: Session = Depends(get_db)):
    svc.delete_feedback(db, feedback_id)
    return {"success": True, "message": "Đã xóa đánh giá"}
