"""Đồng ý gửi giọng nói, câu lệnh, ảnh hóa đơn cho dịch vụ AI bên ngoài (Groq, Google, Cloudinary)."""
import logging
from datetime import datetime
from typing import Any, Dict

from fastapi import Depends, HTTPException, status
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id
from app.models.user_data_consent_model import UserDataConsent

logger = logging.getLogger(__name__)

# Đổi khi nội dung trang Quyền riêng tư đổi (thêm bên nhận dữ liệu, thêm loại dữ liệu): mọi người được hỏi lại.
# Phải trùng POLICY_VERSION ở app (src/constants/privacy.ts).
POLICY_VERSION = "2026-12-26"

CONSENT_REQUIRED = "CONSENT_REQUIRED"


class DataConsentService:

    @staticmethod
    def get(db: Session, user_id: int) -> Dict[str, Any]:
        row = (
            db.query(UserDataConsent)
            .filter(UserDataConsent.user_id == user_id)
            .order_by(UserDataConsent.consent_id.desc())
            .first()
        )
        return {
            "policy_version": POLICY_VERSION,
            "granted": bool(row and row.granted and row.policy_version == POLICY_VERSION),
            "answered_at": row.created_at if row else None,
        }

    @staticmethod
    def save(db: Session, user_id: int, granted: bool, policy_version: str) -> Dict[str, Any]:
        # Rút lại thì luôn nhận; đồng ý thì phải đúng bản đang áp dụng
        if granted and policy_version != POLICY_VERSION:
            raise HTTPException(status.HTTP_409_CONFLICT, "Nội dung quyền riêng tư đã đổi. Bạn cập nhật ứng dụng rồi thử lại nhé.")
        db.add(UserDataConsent(user_id=user_id, policy_version=policy_version, granted=granted, created_at=datetime.now()))
        db.commit()
        return DataConsentService.get(db, user_id)


def require_data_consent(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)) -> None:
    """Chặn trước khi dữ liệu rời máy chủ. DB chưa tạo bảng thì cho qua, để không khóa ghi sổ bằng giọng nói."""
    try:
        granted = DataConsentService.get(db, user_id)["granted"]
    except (OperationalError, ProgrammingError) as e:
        db.rollback()
        logger.warning("[Consent] Chưa đọc được bảng User_Data_Consent, tạm cho qua: %s", type(e).__name__)
        return
    if not granted:
        raise HTTPException(status.HTTP_403_FORBIDDEN, {
            "code": CONSENT_REQUIRED,
            "message": "Bạn chưa đồng ý cho gửi dữ liệu tới dịch vụ AI. Mở Cài đặt, Quyền riêng tư để bật, hoặc dùng Chọn nhanh.",
        })
