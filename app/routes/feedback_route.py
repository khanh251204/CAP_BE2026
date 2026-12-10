"""
Đánh giá / góp ý:
- POST /feedback: người dùng app gửi đánh giá (cần đăng nhập, không cần quyền riêng)
- /admin/feedback: Admin xem thống kê, danh sách, chi tiết, đổi trạng thái / ghi chú, xóa
"""
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_admin_area, require_permission
from app.services import feedback_service as svc

Category = Literal["BUG", "FEATURE", "AI_VOICE", "UX", "OTHER"]
Status = Literal["NEW", "IN_PROGRESS", "RESOLVED", "CLOSED"]


class FeedbackCreateRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    category: Category = "OTHER"
    title: Optional[str] = Field(None, max_length=150)
    message: str = Field(..., min_length=1, max_length=5000)
    contact: Optional[str] = Field(None, max_length=150)


class FeedbackUpdateRequest(BaseModel):
    status: Optional[Status] = None
    admin_note: Optional[str] = Field(None, max_length=5000)


feedback_router = APIRouter(prefix="/feedback", tags=["Feedback"])


@feedback_router.post("")
def submit_feedback(
    payload: FeedbackCreateRequest,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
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
    admin_id: int = Depends(get_current_user_id),
):
    data = svc.update_feedback(db, feedback_id, admin_id, status_=payload.status, admin_note=payload.admin_note)
    return {"success": True, "message": "Đã cập nhật đánh giá", "data": data}


@router.delete("/{feedback_id}", dependencies=[_manage_perm])
def admin_delete_feedback(feedback_id: int, db: Session = Depends(get_db)):
    svc.delete_feedback(db, feedback_id)
    return {"success": True, "message": "Đã xóa đánh giá"}
