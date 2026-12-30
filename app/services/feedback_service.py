"""Đánh giá / góp ý từ app: người dùng gửi, Admin xem, đổi trạng thái, ghi chú, xóa."""
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.feedback_model import Feedback
from app.models.user_model import User

CATEGORIES = ("BUG", "FEATURE", "AI_VOICE", "UX", "OTHER")
STATUSES = ("NEW", "IN_PROGRESS", "RESOLVED", "CLOSED")
MAX_IMAGES = 3


def _clean_image_urls(urls: Optional[List[str]]) -> Optional[str]:
    """Chỉ nhận link https, bỏ trùng, tối đa MAX_IMAGES → JSON text (None nếu không có hình)."""
    out: List[str] = []
    for u in urls or []:
        u = (u or "").strip()
        if u.startswith("https://") and len(u) <= 500 and u not in out:
            out.append(u)
    return json.dumps(out[:MAX_IMAGES]) if out else None


def _parse_image_urls(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [str(u) for u in data if u] if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def _clean(value: Optional[str], max_len: int) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value[:max_len] if value else None


def create_feedback(db: Session, user_id: int, *, rating: int, category: str, message: str,
                    title: Optional[str] = None, contact: Optional[str] = None,
                    image_urls: Optional[List[str]] = None) -> Feedback:
    message = (message or "").strip()
    if not message:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Vui lòng nhập nội dung góp ý")
    row = Feedback(
        user_id=user_id,
        rating=max(1, min(5, int(rating))),
        category=category if category in CATEGORIES else "OTHER",
        title=_clean(title, 150),
        message=message[:5000],
        contact=_clean(contact, 150),
        image_urls=_clean_image_urls(image_urls),
        status="NEW",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def serialize_feedback(row: Feedback, user: Optional[User] = None, handler: Optional[User] = None) -> Dict[str, Any]:
    return {
        "feedback_id": row.feedback_id,
        "user_id": row.user_id,
        "user_name": getattr(user, "full_name", None),
        "user_email": getattr(user, "email", None),
        "rating": row.rating,
        "category": row.category,
        "title": row.title,
        "message": row.message,
        "contact": row.contact,
        "image_urls": _parse_image_urls(getattr(row, "image_urls", None)),
        "status": row.status,
        "admin_note": row.admin_note,
        "handled_by": row.handled_by,
        "handled_by_name": getattr(handler, "full_name", None),
        "handled_at": row.handled_at.isoformat() if row.handled_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _filtered(db: Session, *, search=None, status_=None, category=None, rating=None, date_from=None, date_to=None):
    q = db.query(Feedback, User).outerjoin(User, User.user_id == Feedback.user_id)
    if search and search.strip():
        kw = f"%{search.strip()}%"
        conds = [Feedback.title.ilike(kw), Feedback.message.ilike(kw), Feedback.contact.ilike(kw),
                 User.full_name.ilike(kw), User.email.ilike(kw)]
        if search.strip().isdigit():
            conds.append(Feedback.user_id == int(search.strip()))
        q = q.filter(or_(*conds))
    if status_ and status_ != "ALL":
        q = q.filter(Feedback.status == status_)
    if category and category != "ALL":
        q = q.filter(Feedback.category == category)
    if rating:
        q = q.filter(Feedback.rating == rating)
    if date_from:
        q = q.filter(Feedback.created_at >= date_from)
    if date_to:
        q = q.filter(Feedback.created_at <= date_to)
    return q


def list_feedback(db: Session, *, page: int = 1, limit: int = 20, **filters) -> Dict[str, Any]:
    q = _filtered(db, **filters)
    total = q.count()
    rows = (q.order_by(Feedback.created_at.desc(), Feedback.feedback_id.desc())
            .offset((page - 1) * limit).limit(limit).all())
    return {
        "items": [serialize_feedback(fb, user) for fb, user in rows],
        "pagination": {"page": page, "limit": limit, "total": total,
                       "total_pages": max(1, (total + limit - 1) // limit)},
    }


def get_feedback_stats(db: Session) -> Dict[str, Any]:
    total = db.query(func.count(Feedback.feedback_id)).scalar() or 0
    avg = db.query(func.avg(Feedback.rating)).scalar()
    by_status = dict(db.query(Feedback.status, func.count(Feedback.feedback_id)).group_by(Feedback.status).all())
    by_rating = dict(db.query(Feedback.rating, func.count(Feedback.feedback_id)).group_by(Feedback.rating).all())
    by_category = dict(db.query(Feedback.category, func.count(Feedback.feedback_id)).group_by(Feedback.category).all())
    return {
        "total": total,
        "average_rating": round(float(avg), 2) if avg is not None else 0,
        "by_status": {s: int(by_status.get(s, 0)) for s in STATUSES},
        "by_rating": {str(r): int(by_rating.get(r, 0)) for r in range(1, 6)},
        "by_category": {c: int(by_category.get(c, 0)) for c in CATEGORIES},
    }


def _get_or_404(db: Session, feedback_id: int) -> Feedback:
    row = db.query(Feedback).filter(Feedback.feedback_id == feedback_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy đánh giá")
    return row


def get_feedback_detail(db: Session, feedback_id: int) -> Dict[str, Any]:
    row = _get_or_404(db, feedback_id)
    user = db.query(User).filter(User.user_id == row.user_id).first()
    handler = db.query(User).filter(User.user_id == row.handled_by).first() if row.handled_by else None
    return serialize_feedback(row, user, handler)


def update_feedback(db: Session, feedback_id: int, admin_id: int, *,
                    status_: Optional[str] = None, admin_note: Optional[str] = None) -> Dict[str, Any]:
    row = _get_or_404(db, feedback_id)
    if status_ is not None:
        if status_ not in STATUSES:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Trạng thái không hợp lệ")
        row.status = status_
    if admin_note is not None:
        row.admin_note = admin_note.strip()[:5000] or None
    row.handled_by = admin_id
    row.handled_at = datetime.now()
    db.commit()
    return get_feedback_detail(db, feedback_id)


def delete_feedback(db: Session, feedback_id: int) -> None:
    row = _get_or_404(db, feedback_id)
    db.delete(row)
    db.commit()
