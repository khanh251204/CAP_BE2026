"""
Số liệu quản trị cho các tính năng riêng của v2: nhân viên cửa hàng, đồng ý dữ liệu, kiểm hóa đơn XML.

Chỉ đọc. Không trả mã mời, số tài khoản nhận tiền, số hóa đơn, số tiền hay hàng hóa của cửa hàng.
"""
import json
from math import ceil
from typing import Any, Dict, List, Optional

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, aliased

from app.configs.store_roles import PERMISSION_GROUPS
from app.models.checked_invoice_model import CheckedInvoice
from app.models.receiving_bank_account_model import ReceivingBankAccount
from app.models.role_permission_model import Role
from app.models.store_member_model import StoreMember
from app.models.store_model import Store
from app.models.user_data_consent_model import UserDataConsent
from app.models.user_model import User
from app.services.data_consent_service import POLICY_VERSION
from app.utils.vn_search import vn_ilike

TOP_SELLERS = 5


def paged(query, page: int, limit: int, to_item) -> Dict[str, Any]:
    """`query` đã có order_by. Trả về đúng dạng { items, pagination } của các API admin."""
    total = query.order_by(None).count()
    return {
        "items": [to_item(row) for row in query.offset((page - 1) * limit).limit(limit).all()],
        "pagination": {"page": page, "limit": limit, "total": total, "total_pages": ceil(total / limit)},
    }


def user_view(user: User) -> Dict[str, Any]:
    return {"user_id": user.user_id, "full_name": user.full_name, "email": user.email, "store_name": user.store_name}


def user_matches(user, term: str):
    """Khớp tên, email hoặc tên cửa hàng của một người, không phân biệt dấu."""
    return or_(vn_ilike(user.full_name, term), user.email.ilike(f"%{term}%"),
               user.store_rel.has(vn_ilike(Store.store_name, term)))


def _counts(row) -> Dict[str, int]:
    return {k: int(v or 0) for k, v in row._mapping.items()}


def _count_if(condition):
    return func.sum(case((condition, 1), else_=0))


class AdminStoreMemberService:

    @staticmethod
    def list(db: Session, page: int, limit: int, search: Optional[str], status: Optional[str]) -> Dict[str, Any]:
        owner = aliased(User)
        q = (db.query(StoreMember, User, owner).join(User, User.user_id == StoreMember.user_id)
             .join(owner, owner.user_id == StoreMember.owner_user_id))
        if status:
            q = q.filter(StoreMember.status == status)
        if search and search.strip():
            q = q.filter(or_(user_matches(User, search.strip()), user_matches(owner, search.strip())))

        def item(row):
            member, staff, boss = row
            granted = json.loads(member.granted_groups or "[]")
            return {
                "member_id": member.member_id, "status": member.status, "created_at": member.created_at,
                "staff": user_view(staff), "owner": user_view(boss),
                "granted_titles": [g["title"] for g in PERMISSION_GROUPS if g["key"] in granted],
            }
        return paged(q.order_by(StoreMember.created_at.desc(), StoreMember.member_id.desc()), page, limit, item)

    @staticmethod
    def summary(db: Session) -> Dict[str, int]:
        row = db.query(
            func.count(func.distinct(StoreMember.owner_user_id)).label("stores"),
            _count_if(StoreMember.status == "ACTIVE").label("active"),
            _count_if(StoreMember.status == "PENDING").label("pending"),
        ).one()
        qr = db.query(func.count(func.distinct(ReceivingBankAccount.user_id))).scalar()
        return {**_counts(row), "qr_stores": int(qr or 0)}


class AdminDataConsentService:
    """Trạng thái từng người theo câu trả lời mới nhất: GRANTED | OUTDATED (đồng ý bản cũ) | REVOKED | NONE (chưa trả lời)."""

    _status = case(
        (UserDataConsent.consent_id.is_(None), "NONE"),
        (UserDataConsent.granted.is_(False), "REVOKED"),
        (UserDataConsent.policy_version == POLICY_VERSION, "GRANTED"),
        else_="OUTDATED",
    )

    @classmethod
    def _query(cls, db: Session, *columns):
        latest = (db.query(UserDataConsent.user_id, func.max(UserDataConsent.consent_id).label("consent_id"))
                  .group_by(UserDataConsent.user_id).subquery())
        return (db.query(*columns).select_from(User)
                .outerjoin(Role, Role.role_id == User.role_id)
                # Nối hai bước: TiDB không cho truy vấn con trong ON
                .outerjoin(latest, latest.c.user_id == User.user_id)
                .outerjoin(UserDataConsent, UserDataConsent.consent_id == latest.c.consent_id)
                .filter(or_(Role.role_name.is_(None), func.upper(Role.role_name) != "ADMIN")))

    @classmethod
    def list(cls, db: Session, page: int, limit: int, search: Optional[str], status: Optional[str]) -> Dict[str, Any]:
        q = cls._query(db, User, UserDataConsent, cls._status.label("status"))
        if status:
            q = q.filter(cls._status == status)
        if search and search.strip():
            q = q.filter(user_matches(User, search.strip()))
        # Người trả lời gần nhất lên đầu, chưa trả lời xuống cuối
        q = q.order_by(UserDataConsent.consent_id.is_(None), UserDataConsent.consent_id.desc(), User.user_id.desc())
        return paged(q, page, limit, lambda r: {
            "user": user_view(r[0]), "status": r[2],
            "policy_version": r[1].policy_version if r[1] else None, "answered_at": r[1].created_at if r[1] else None,
        })

    @classmethod
    def summary(cls, db: Session) -> Dict[str, Any]:
        row = cls._query(
            db, func.count(User.user_id).label("total"),
            *[_count_if(cls._status == s).label(s.lower()) for s in ("GRANTED", "OUTDATED", "REVOKED", "NONE")],
        ).one()
        return {"policy_version": POLICY_VERSION, **_counts(row)}

    @staticmethod
    def history(db: Session, user_id: int) -> List[Dict[str, Any]]:
        rows = (db.query(UserDataConsent).filter(UserDataConsent.user_id == user_id)
                .order_by(UserDataConsent.consent_id.desc()).all())
        return [{"consent_id": r.consent_id, "granted": r.granted, "policy_version": r.policy_version,
                 "created_at": r.created_at} for r in rows]


class AdminInvoiceCheckService:

    @staticmethod
    def list(db: Session, page: int, limit: int, search: Optional[str], level: Optional[str]) -> Dict[str, Any]:
        q = db.query(CheckedInvoice, User).join(User, User.user_id == CheckedInvoice.user_id)
        if level:
            q = q.filter(CheckedInvoice.level == level)
        if search and search.strip():
            term = search.strip()
            q = q.filter(or_(CheckedInvoice.seller_tax_code.like(f"%{term}%"), user_matches(User, term)))

        def item(row):
            check, user = row
            # Chỉ lấy tiêu đề: phần giải thích có tên nhà cung cấp và số tiền của cửa hàng
            findings = json.loads(check.result).get("findings", [])
            return {
                "check_id": check.check_id, "user": user_view(user), "level": check.level,
                "seller_tax_code": check.seller_tax_code, "checked_at": check.checked_at,
                "reasons": [f["title"] for f in findings if f["level"] != "ok"],
            }
        return paged(q.order_by(CheckedInvoice.checked_at.desc(), CheckedInvoice.check_id.desc()), page, limit, item)

    @staticmethod
    def summary(db: Session) -> Dict[str, Any]:
        row = db.query(
            func.count(CheckedInvoice.check_id).label("total"),
            func.count(func.distinct(CheckedInvoice.user_id)).label("users"),
            *[_count_if(CheckedInvoice.level == lv).label(lv) for lv in ("ok", "review", "serious")],
        ).one()
        # Một mã số thuế bị báo nghiêm trọng ở nhiều cửa hàng là dấu hiệu đáng xem trước
        shops = func.count(func.distinct(CheckedInvoice.user_id))
        sellers = (db.query(CheckedInvoice.seller_tax_code, func.count(CheckedInvoice.check_id), shops)
                   .filter(CheckedInvoice.level == "serious", CheckedInvoice.seller_tax_code.isnot(None))
                   .group_by(CheckedInvoice.seller_tax_code)
                   .order_by(shops.desc(), func.count(CheckedInvoice.check_id).desc()).limit(TOP_SELLERS).all())
        return {**_counts(row), "top_sellers": [{"tax_code": c, "checks": n, "users": u} for c, n, u in sellers]}
