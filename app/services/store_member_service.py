"""Chủ cửa hàng mời nhân viên, duyệt, bật tắt quyền; nhân viên nhập mã, rời cửa hàng."""
import json
import logging
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.configs.store_roles import GROUP_KEYS, PERMISSION_GROUPS
from app.models.store_member_model import StoreInvite, StoreMember
from app.models.user_model import User
from app.services.permission_service import PermissionService

logger = logging.getLogger(__name__)

PENDING, ACTIVE = "PENDING", "ACTIVE"
INVITE_HOURS = 24
MAX_MEMBERS = 20
# Mã chỉ có 6 số: chặn dò. Dò trúng cũng chưa vào được vì chủ còn phải duyệt
MAX_WRONG, WRONG_WINDOW = 5, 15 * 60
_wrong: Dict[int, List[float]] = {}
_lock = threading.Lock()


def _error(code: int, message: str) -> HTTPException:
    return HTTPException(code, message)


def _shop_name(owner: Optional[User]) -> str:
    return (owner.store_name or f"Cửa hàng của {owner.full_name}") if owner else "Cửa hàng"


def _groups(row: StoreMember) -> List[str]:
    saved = json.loads(row.granted_groups or "[]")
    return [k for k in GROUP_KEYS if k in saved]


def _notify(user_id: int, title: str, description: str, kind: str = "SYSTEM") -> None:
    """`kind` là loại thông báo, app dựa vào đó để bấm vào là mở đúng màn. Thông báo hỏng không được làm hỏng thao tác chính."""
    try:
        from app.services.notification_service import NotificationService
        NotificationService.create_notification({
            "userId": str(user_id), "title": title, "description": description, "notificationType": kind,
            "icon": "account-group", "iconColor": "#FFFFFF", "borderColor": "#0D9488", "isRead": False,
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("[Store] Không gửi được thông báo: %s", type(e).__name__)


class StoreMemberService:

    # ------------------------------------------------------------ Phía chủ
    @staticmethod
    def overview(db: Session, owner_id: int) -> Dict[str, Any]:
        rows = (
            db.query(StoreMember, User).join(User, User.user_id == StoreMember.user_id)
            .filter(StoreMember.owner_user_id == owner_id).order_by(StoreMember.member_id).all()
        )
        invite = db.query(StoreInvite).filter(
            StoreInvite.owner_user_id == owner_id, StoreInvite.expires_at > datetime.now()).first()
        return {
            "store_name": _shop_name(db.get(User, owner_id)),
            "groups": [{k: g[k] for k in ("key", "title", "detail")} for g in PERMISSION_GROUPS],
            "members": [{
                "member_id": m.member_id, "full_name": u.full_name, "email": u.email, "status": m.status,
                "granted_groups": _groups(m), "created_at": m.created_at,
            } for m, u in rows],
            "invite": {"code": invite.code, "expires_at": invite.expires_at} if invite else None,
        }

    @staticmethod
    def create_invite(db: Session, owner_id: int) -> None:
        now = datetime.now()
        for _ in range(5):
            code = f"{secrets.randbelow(1_000_000):06d}"
            db.query(StoreInvite).filter(StoreInvite.code == code, StoreInvite.expires_at <= now).delete()
            row = db.query(StoreInvite).filter_by(owner_user_id=owner_id).first() or StoreInvite(owner_user_id=owner_id)
            row.code, row.expires_at = code, now + timedelta(hours=INVITE_HOURS)
            db.add(row)
            try:
                db.commit()
                return
            except IntegrityError:      # trùng mã của cửa hàng khác, hoặc bấm hai lần cùng lúc
                db.rollback()
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "Chưa tạo được mã. Bạn thử lại nhé.")

    @staticmethod
    def cancel_invite(db: Session, owner_id: int) -> None:
        db.query(StoreInvite).filter_by(owner_user_id=owner_id).delete()
        db.commit()

    @staticmethod
    def _member_of(db: Session, owner_id: int, member_id: int) -> StoreMember:
        row = db.query(StoreMember).filter_by(member_id=member_id, owner_user_id=owner_id).first()
        if not row:
            raise _error(status.HTTP_404_NOT_FOUND, "Không tìm thấy nhân viên này.")
        return row

    @classmethod
    def update_member(cls, db: Session, owner_id: int, member_id: int,
                      approve: bool = False, groups: Optional[List[str]] = None) -> None:
        row = cls._member_of(db, owner_id, member_id)
        joined = approve and row.status == PENDING
        if joined:
            # Trong lúc chờ duyệt, người này có thể đã tự nhận nhân viên riêng
            if db.query(StoreMember.member_id).filter_by(owner_user_id=row.user_id).first():
                raise _error(status.HTTP_409_CONFLICT, "Người này đang là chủ một cửa hàng có nhân viên, chưa thêm được.")
            row.status = ACTIVE
        if groups is not None:
            row.granted_groups = json.dumps([k for k in GROUP_KEYS if k in groups])
        user_id = row.user_id
        db.commit()
        PermissionService.clear_cache(user_id)
        if joined:
            _notify(user_id, "Bạn đã vào cửa hàng", f"{_shop_name(db.get(User, owner_id))} đã đồng ý. Mở ứng dụng là ghi sổ được ngay.", "STORE_APPROVED")

    @classmethod
    def remove_member(cls, db: Session, owner_id: int, member_id: int) -> None:
        row = cls._member_of(db, owner_id, member_id)
        user_id, waiting = row.user_id, row.status == PENDING
        db.delete(row)
        db.commit()
        PermissionService.clear_cache(user_id)
        shop = _shop_name(db.get(User, owner_id))
        if waiting:
            _notify(user_id, "Yêu cầu vào cửa hàng bị từ chối", f"{shop} chưa nhận yêu cầu của bạn.", "STORE_REMOVED")
        else:
            _notify(user_id, "Bạn đã nghỉ ở cửa hàng", f"{shop} đã cho bạn nghỉ. Ứng dụng quay về sổ của riêng bạn.", "STORE_REMOVED")

    # ------------------------------------------------------------ Phía nhân viên
    @staticmethod
    def membership(db: Session, user_id: int) -> Optional[Dict[str, Any]]:
        row = db.query(StoreMember).filter_by(user_id=user_id).first()
        if not row:
            return None
        owner = db.get(User, row.owner_user_id)
        wanted = _groups(row)
        return {
            "store_name": _shop_name(owner), "owner_name": owner.full_name if owner else "", "status": row.status,
            "granted_titles": [g["title"] for g in PERMISSION_GROUPS if g["key"] in wanted],
        }

    @classmethod
    def join(cls, db: Session, user_id: int, code: str) -> Dict[str, Any]:
        now = time.monotonic()
        with _lock:
            recent = [t for t in _wrong.get(user_id, []) if now - t < WRONG_WINDOW]
            _wrong[user_id] = recent
            if len(recent) >= MAX_WRONG:
                raise _error(status.HTTP_429_TOO_MANY_REQUESTS, "Bạn nhập sai nhiều lần. Chờ 15 phút rồi thử lại nhé.")
            recent.append(now)          # tính trước, đúng mã thì xóa: gửi dồn dập cũng không vượt được
        invite = db.query(StoreInvite).filter(StoreInvite.code == code, StoreInvite.expires_at > datetime.now()).first()
        if not invite:
            raise _error(status.HTTP_404_NOT_FOUND, "Mã không đúng hoặc đã hết hạn. Bạn hỏi lại chủ cửa hàng.")
        with _lock:
            _wrong.pop(user_id, None)
        owner_id = invite.owner_user_id
        if owner_id == user_id:
            raise _error(status.HTTP_409_CONFLICT, "Đây là mã của chính cửa hàng bạn. Hãy đưa mã này cho nhân viên.")
        if db.query(StoreMember.member_id).filter_by(user_id=user_id).first():
            raise _error(status.HTTP_409_CONFLICT, "Bạn đang ở trong một cửa hàng. Hãy rời cửa hàng đó trước.")
        if db.query(StoreMember.member_id).filter_by(owner_user_id=user_id).first():
            raise _error(status.HTTP_409_CONFLICT, "Cửa hàng của bạn đang có nhân viên nên bạn chưa vào cửa hàng khác được.")
        if PermissionService.get_user_access(user_id).is_admin:
            raise _error(status.HTTP_403_FORBIDDEN, "Tài khoản quản trị không dùng làm nhân viên được.")
        if db.query(StoreMember.member_id).filter_by(owner_user_id=owner_id).count() >= MAX_MEMBERS:
            raise _error(status.HTTP_409_CONFLICT, f"Cửa hàng này đã đủ {MAX_MEMBERS} nhân viên.")
        db.add(StoreMember(user_id=user_id, owner_user_id=owner_id, status=PENDING, granted_groups="[]", created_at=datetime.now()))
        try:
            db.commit()
        except IntegrityError:          # bấm hai lần cùng lúc
            db.rollback()
        me = db.get(User, user_id)
        _notify(owner_id, "Có người xin vào cửa hàng", f"{me.full_name} vừa nhập mã mời. Mở mục Nhân viên để duyệt.", "STORE_JOIN_REQUEST")
        return cls.membership(db, user_id)

    @staticmethod
    def leave(db: Session, user_id: int) -> None:
        row = db.query(StoreMember).filter_by(user_id=user_id).first()
        if not row:
            return
        owner_id, waiting = row.owner_user_id, row.status == PENDING
        db.delete(row)
        db.commit()
        PermissionService.clear_cache(user_id)
        me = db.get(User, user_id)
        name = me.full_name if me else "Một nhân viên"
        if waiting:
            _notify(owner_id, "Đã hủy yêu cầu vào cửa hàng", f"{name} đã hủy yêu cầu vào cửa hàng.", "STORE_STAFF_LEFT")
        else:
            _notify(owner_id, "Nhân viên đã rời cửa hàng", f"{name} vừa rời cửa hàng.", "STORE_STAFF_LEFT")


def recorded_by(db: Session, owner_id: int, transaction_ids: List[int]) -> Dict[int, str]:
    """Tên nhân viên đã ghi từng giao dịch, lấy từ Audit Log. Chủ tự ghi, hoặc vết đã tắt / đã dọn, thì không có."""
    if not transaction_ids:
        return {}
    from app.models.audit_log_model import AuditLog
    rows = (
        db.query(AuditLog.entity_id, User.full_name).join(User, User.user_id == AuditLog.actor_user_id)
        .filter(AuditLog.entity_type == "TRANSACTION", AuditLog.action == "CREATE", AuditLog.actor_role == "USER",
                AuditLog.transaction_id.in_(transaction_ids), AuditLog.owner_user_id == owner_id,
                AuditLog.actor_user_id != owner_id)
        .all()
    )
    return {tx_id: name for tx_id, name in rows}


def with_owner_store(db: Session, result: Dict[str, Any]) -> Dict[str, Any]:
    """Hồ sơ của nhân viên hiện tên và ngành hàng của cửa hàng đang làm."""
    access = PermissionService.get_user_access(result["user"]["userId"])
    owner = db.get(User, access.owner_id) if access.owner_id else None
    if owner:
        result["user"].update(storeName=_shop_name(owner), businessField=owner.business_type, businessType=owner.business_type,
                              addressDetail=owner.address_detail, role="STAFF")
    return result
