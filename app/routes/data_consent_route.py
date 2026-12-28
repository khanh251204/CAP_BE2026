from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id
from app.services.data_consent_service import DataConsentService

data_consent_router = APIRouter(prefix="/users/me/data-consent", tags=["Data Consent"])


class DataConsentRequest(BaseModel):
    granted: bool
    policy_version: str = Field(..., min_length=1, max_length=20, description="Bản quyền riêng tư app đang hiện")


class DataConsentResponse(BaseModel):
    policy_version: str
    granted: bool = Field(..., description="Đã đồng ý đúng bản đang áp dụng")
    answered_at: Optional[datetime] = None


@data_consent_router.get("", response_model=DataConsentResponse, summary="Đã đồng ý gửi dữ liệu cho AI chưa")
def get_consent(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    return DataConsentService.get(db, user_id)


@data_consent_router.put("", response_model=DataConsentResponse, summary="Đồng ý hoặc rút lại")
def save_consent(request: DataConsentRequest, db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    return DataConsentService.save(db, user_id, request.granted, request.policy_version)
