"""
Tra cứu theo từng người dùng — dành cho vai trò Nhân viên quản trị (ADMIN_STAFF), chỉ đọc.

Khác các trang quản trị khác: không có API nào trả danh sách toàn hệ thống.
Phải tìm ra một người dùng trước, rồi mọi dữ liệu đều bị khóa theo user_id của người đó.
"""
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.configs.jwt import ADMIN_PERMISSION_PREFIXES
from app.models.role_permission_model import Permission, Role
from app.models.store_model import Store
from app.models.user_model import User
from app.schemas.admin_lookup_schema import AdminLookupUserListResponse
from app.services.admin_product_service import AdminProductService
from app.services.admin_transaction_service import AdminTransactionService
from app.services.admin_user_service import AdminUserService
from app.services.admin_voice_service import AdminVoiceService
from app.services.system_log_service import log_event
from app.utils.vn_search import vn_ilike

MIN_KEYWORD = 3     # từ khóa ngắn hơn sẽ khớp gần hết hệ thống
MAX_RESULTS = 10    # không phân trang: nhiều hơn thì phải nhập rõ hơn


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Không tìm thấy {what}")


def _is_store_user():
    """Loại tài khoản quản trị (ADMIN hoặc vai trò có quyền quản trị) khỏi tra cứu."""
    admin_role = or_(
        Role.role_name == "ADMIN",
        Role.permissions.any(or_(*[Permission.code.startswith(p, autoescape=True) for p in ADMIN_PERMISSION_PREFIXES])),
    )
    return or_(User.role_id.is_(None), ~User.role_rel.has(admin_role))


def _phone_match(keyword: str):
    """Phải nhập đủ số; 0905..., +84905... và 84905... được coi là một."""
    digits = "".join(ch for ch in keyword if ch.isdigit())
    if len(digits) < 9 or any(ch not in "0123456789+-. ()" for ch in keyword):
        return None
    tail = digits[-9:]
    return User.phone_number.in_([f"0{tail}", f"84{tail}", f"+84{tail}", tail, keyword])


class AdminLookupService:

    @staticmethod
    def search_users(db: Session, keyword: str) -> AdminLookupUserListResponse:
        kw = (keyword or "").strip()
        conditions = []
        if kw.lstrip("#").isdigit() and len(kw.lstrip("#")) < 9:
            conditions.append(User.user_id == int(kw.lstrip("#")))
        elif len(kw) < MIN_KEYWORD:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Nhập ít nhất {MIN_KEYWORD} ký tự để tra cứu",
            )
        elif "@" in kw:
            conditions.append(func.lower(User.email) == kw.lower())
        else:
            phone = _phone_match(kw)
            if phone is not None:
                conditions.append(phone)
            else:
                conditions += [vn_ilike(User.full_name, kw), User.store_rel.has(vn_ilike(Store.store_name, kw))]

        rows = (
            db.query(User)
            .filter(and_(_is_store_user(), or_(*conditions)))
            .order_by(User.full_name.asc(), User.user_id.asc())
            .limit(MAX_RESULTS + 1)
            .all()
        )
        return AdminLookupUserListResponse(
            items=[AdminUserService.user_to_list_item(u) for u in rows[:MAX_RESULTS]],
            has_more=len(rows) > MAX_RESULTS,
        )

    @staticmethod
    def _require_user(db: Session, user_id: int) -> None:
        if not db.query(User.user_id).filter(User.user_id == user_id, _is_store_user()).first():
            raise _not_found("người dùng")

    @classmethod
    def get_user(cls, db: Session, user_id: int, actor_id: int):
        cls._require_user(db, user_id)
        # Lưu vết ai đã mở hồ sơ của ai
        log_event("INFO", "ADMIN", f"Tra cứu hồ sơ người dùng #{user_id}", detail={"target_user_id": user_id}, user_id=actor_id)
        return AdminUserService.get_user_detail(db=db, user_id=user_id)

    @classmethod
    def list_products(cls, db: Session, user_id: int, page: int, limit: int, search: Optional[str]):
        cls._require_user(db, user_id)
        return AdminProductService.list_products(db=db, user_id=user_id, page=page, limit=limit, search=search)

    @classmethod
    def list_transactions(cls, db: Session, user_id: int, page: int, limit: int, search: Optional[str]):
        cls._require_user(db, user_id)
        return AdminTransactionService.list_transactions(db=db, user_id=user_id, page=page, limit=limit, search=search)

    @classmethod
    def get_transaction(cls, db: Session, user_id: int, transaction_id: int):
        cls._require_user(db, user_id)
        data = AdminTransactionService.get_transaction_detail(db=db, transaction_id=transaction_id)
        if data["user_id"] != user_id:
            raise _not_found("giao dịch")
        return data

    @classmethod
    def list_voice_records(cls, db: Session, user_id: int, page: int, limit: int, search: Optional[str]):
        cls._require_user(db, user_id)
        result = AdminVoiceService.list_voice_records(db=db, user_id=user_id, page=page, limit=limit, search=search)
        for item in result.items:
            item.audio_url = None  # chỉ xem nội dung, không nghe lại ghi âm
        return result

    @classmethod
    def get_voice_record(cls, db: Session, user_id: int, voice_id: int):
        cls._require_user(db, user_id)
        result = AdminVoiceService.get_voice_record_detail(db=db, voice_id=voice_id)
        if not result.user or result.user.id != user_id:
            raise _not_found("bản ghi giọng nói")
        result.audio = None
        return result
