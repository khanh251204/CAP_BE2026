"""
Điều khoản.

  /legal/documents/{doc_type}            Công khai: bản đang áp dụng (màn Đăng ký, trang web)
  /users/me/legal-consents/{doc_type}    Người dùng xem và chọn từng mục đích
  /admin/legal/...                       Soạn, đăng, xem ai đã đồng ý
"""
from datetime import datetime
from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_admin_area, require_permission
from app.services import legal_service
from app.services.system_log_service import log_event

legal_router = APIRouter(tags=["Legal"])

router = APIRouter(
    prefix="/admin/legal",
    tags=["Admin - Legal"],
    dependencies=[Depends(require_admin_area), Depends(require_permission("system:setting_manage"))],
)


class ConsentRequest(BaseModel):
    document_id: int = Field(..., description="Bản người dùng đang xem")
    grants: Dict[str, bool] = Field(..., description='vd {"VOICE_PROCESSING": true, "VOICE_TRAINING": false}')


class DraftUpdateRequest(BaseModel):
    version: Optional[str] = Field(None, max_length=20)
    title: Optional[str] = Field(None, max_length=200)
    content: Optional[str] = Field(None, max_length=200_000)
    change_note: Optional[str] = Field(None, max_length=500)


class DraftCreateRequest(DraftUpdateRequest):
    doc_type: str
    version: str = Field(..., max_length=20)


class PublishRequest(BaseModel):
    effective_at: Optional[datetime] = Field(None, description="Trống = có hiệu lực ngay")


def _ok(data):
    return {"success": True, "data": data}


@legal_router.get("/legal/documents/{doc_type}", summary="Bản điều khoản đang áp dụng")
def get_public_document(doc_type: str, db: Session = Depends(get_db)):
    return _ok(legal_service.public_document(db, doc_type))


@legal_router.get("/users/me/legal-consents/{doc_type}", summary="Tôi đã đồng ý những mục đích nào")
def get_my_consent(doc_type: str, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    return _ok(legal_service.my_consent(db, user_id, doc_type))


@legal_router.put("/users/me/legal-consents/{doc_type}", summary="Đồng ý hoặc rút lại từng mục đích")
def save_my_consent(doc_type: str, payload: ConsentRequest, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    return _ok(legal_service.save_consent(db, user_id, doc_type, payload.document_id, payload.grants))


@router.get("/documents", summary="Mọi bản điều khoản")
def list_documents(db: Session = Depends(get_db)):
    return _ok(legal_service.admin_list(db))


@router.post("/documents", status_code=201, summary="Tạo bản nháp")
def create_document(payload: DraftCreateRequest, db: Session = Depends(get_db), admin_id: int = Depends(get_current_user_id)):
    return _ok(legal_service.create_draft(db, admin_id, **payload.model_dump()))


@router.put("/documents/{document_id}", summary="Sửa bản nháp")
def update_document(document_id: int, payload: DraftUpdateRequest, db: Session = Depends(get_db)):
    return _ok(legal_service.update_draft(db, document_id, payload.model_dump(exclude_unset=True)))


@router.delete("/documents/{document_id}", summary="Xóa bản nháp")
def delete_document(document_id: int, db: Session = Depends(get_db)):
    legal_service.delete_draft(db, document_id)
    return _ok(None)


@router.post("/documents/{document_id}/publish", summary="Đăng bản nháp, sau đó không sửa được nữa")
def publish_document(document_id: int, payload: PublishRequest, db: Session = Depends(get_db),
                     admin_id: int = Depends(get_current_user_id)):
    data = legal_service.publish(db, admin_id, document_id, payload.effective_at)
    log_event("INFO", "ADMIN", f"Admin đăng điều khoản {data['doc_type']} bản {data['version']}",
              detail={"document_id": document_id}, user_id=admin_id)
    return _ok(data)


@router.get("/consents", summary="Ai đã đồng ý / rút lại")
def list_consents(page: int = Query(1, ge=1), limit: int = Query(20, ge=1, le=100),
                  search: Optional[str] = Query(None, max_length=100), db: Session = Depends(get_db)):
    return _ok(legal_service.admin_consents(db, page, limit, search))
