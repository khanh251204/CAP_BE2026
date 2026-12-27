"""
Tra cứu theo từng người dùng (chỉ GET), dành cho vai trò Nhân viên quản trị (ADMIN_STAFF).

  GET /admin/lookup/users?q=                          — Tìm người dùng (bắt buộc có từ khóa, tối đa 10 kết quả)
  GET /admin/lookup/users/{user_id}                   — Hồ sơ
  GET /admin/lookup/users/{user_id}/products          — Sản phẩm của người đó
  GET /admin/lookup/users/{user_id}/transactions[/id] — Giao dịch của người đó
  GET /admin/lookup/users/{user_id}/voice-records[/id]— Nhật ký voice của người đó (không có ghi âm)
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import authenticate_user, require_admin_area, require_permission
from app.schemas.admin_lookup_schema import AdminLookupUserListResponse
from app.schemas.admin_product_schema import AdminProductListResponse
from app.schemas.admin_transaction_schema import AdminTransactionDetailResponse, AdminTransactionListResponse
from app.schemas.admin_user_schema import AdminUserDetailResponse
from app.schemas.admin_voice_schema import AdminVoiceDetailResponse, AdminVoiceListResponse
from app.services.admin_lookup_service import AdminLookupService

router = APIRouter(
    prefix="/admin/lookup/users",
    tags=["Admin - User Lookup (read-only)"],
    dependencies=[Depends(require_admin_area), Depends(require_permission("admin_lookup:read"))],
)


@router.get("", response_model=AdminLookupUserListResponse, summary="Tìm người dùng cần tra cứu")
def search_users(
    q: str = Query(..., max_length=100, description="Email hoặc SĐT đầy đủ, mã người dùng, hoặc tên / tên cửa hàng"),
    db: Session = Depends(get_db),
):
    return AdminLookupService.search_users(db, q)


@router.get("/{user_id}", response_model=AdminUserDetailResponse, summary="Hồ sơ người dùng")
def get_user(user_id: int, current_user: dict = Depends(authenticate_user), db: Session = Depends(get_db)):
    return AdminLookupService.get_user(db, user_id, actor_id=int(current_user["sub"]))


@router.get("/{user_id}/products", response_model=AdminProductListResponse, summary="Sản phẩm của người dùng")
def list_products(
    user_id: int,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
):
    return AdminLookupService.list_products(db, user_id, page, limit, search)


@router.get("/{user_id}/transactions", response_model=AdminTransactionListResponse, summary="Giao dịch của người dùng")
def list_transactions(
    user_id: int,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
):
    return AdminLookupService.list_transactions(db, user_id, page, limit, search)


@router.get(
    "/{user_id}/transactions/{transaction_id}",
    response_model=AdminTransactionDetailResponse,
    summary="Chi tiết giao dịch của người dùng",
)
def get_transaction(user_id: int, transaction_id: int, db: Session = Depends(get_db)):
    return AdminLookupService.get_transaction(db, user_id, transaction_id)


@router.get("/{user_id}/voice-records", response_model=AdminVoiceListResponse, summary="Nhật ký voice của người dùng")
def list_voice_records(
    user_id: int,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None, max_length=100),
    db: Session = Depends(get_db),
):
    return AdminLookupService.list_voice_records(db, user_id, page, limit, search)


@router.get(
    "/{user_id}/voice-records/{voice_id}",
    response_model=AdminVoiceDetailResponse,
    summary="Chi tiết bản ghi voice của người dùng (không kèm ghi âm)",
)
def get_voice_record(user_id: int, voice_id: int, db: Session = Depends(get_db)):
    return AdminLookupService.get_voice_record(db, user_id, voice_id)
