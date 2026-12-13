from datetime import datetime
from typing import Optional, List, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_, func, cast, case, String

from app.models.user_model import User
from app.utils.vn_search import vn_ilike


class AdminUserRepository:

    @staticmethod
    def get_users(
        db: Session,
        page: int = 1,
        limit: int = 20,
        search: Optional[str] = None,
        role: Optional[str] = None,
        status: Optional[str] = None,
        business_type: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None
    ) -> Tuple[List[User], int]:
        """
        Truy vấn danh sách người dùng phía database với Search, Filter và Pagination tối ưu.
        Trả về: (users, total_count)
        """
        query = db.query(User)
        filters = []
        now = datetime.utcnow()

        # 1. Search (full_name, email, phone_number, store_name, region, ward_name, user_id) — hỗ trợ tìm không dấu
        if search and search.strip():
            from app.models.store_model import Store
            raw_kw = search.strip()
            kw = f"%{raw_kw}%"
            filters.append(
                or_(
                    vn_ilike(User.full_name, raw_kw),
                    User.email.ilike(kw),
                    User.phone_number.ilike(kw),
                    cast(User.user_id, String).ilike(kw),
                    vn_ilike(User.region, raw_kw),
                    vn_ilike(User.ward_name, raw_kw),
                    User.store_rel.has(vn_ilike(Store.store_name, raw_kw)),
                )
            )

        # 2. Filter theo Role
        if role and role.strip():
            from app.models.role_permission_model import Role
            clean_role = role.strip()
            if clean_role.upper() == "USER":
                filters.append(
                    or_(
                        User.role_id.is_(None),
                        User.role_rel.has(Role.role_name.ilike(clean_role)),
                    )
                )
            else:
                filters.append(User.role_rel.has(Role.role_name.ilike(clean_role)))

        # 3. Filter theo Business Type
        if business_type and business_type.strip():
            filters.append(User.business_type.ilike(business_type.strip()))

        # 4. Filter theo Status (sử dụng lock_until và is_verified có sẵn trong ERD)
        if status and status.strip():
            clean_status = status.strip().upper()
            if clean_status == "LOCKED":
                filters.append(
                    and_(
                        User.lock_until.isnot(None),
                        User.lock_until > now
                    )
                )
            elif clean_status == "ACTIVE":
                filters.append(
                    and_(
                        User.is_verified.is_(True),
                        or_(
                            User.lock_until.is_(None),
                            User.lock_until <= now
                        )
                    )
                )
            elif clean_status in ("UNVERIFIED", "INACTIVE", "PENDING"):
                filters.append(
                    and_(
                        User.is_verified.is_(False),
                        or_(
                            User.lock_until.is_(None),
                            User.lock_until <= now
                        )
                    )
                )

        # 5. Filter theo khoảng thời gian tạo
        if from_date is not None:
            filters.append(User.created_at >= from_date)
        if to_date is not None:
            filters.append(User.created_at <= to_date)

        if filters:
            query = query.filter(and_(*filters))

        # Đếm tổng số bản ghi thỏa điều kiện lọc trực tiếp tại database
        total_count = query.with_entities(func.count(User.user_id)).scalar() or 0

        # Phân trang và sắp xếp giảm dần theo thời gian tạo
        offset = (page - 1) * limit
        users = (
            query
            .order_by(User.created_at.desc(), User.user_id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

        return users, total_count

    @staticmethod
    def get_user_by_id(
        db: Session,
        user_id: int
    ) -> Optional[User]:
        """
        Lấy thông tin người dùng theo ID.
        """
        return db.query(User).filter(User.user_id == user_id).first()

    @staticmethod
    def lock_user(
        db: Session,
        user: User,
        lock_until: datetime
    ) -> User:
        """
        Khóa tài khoản người dùng bằng cách gán lock_until trong tương lai.
        """
        user.lock_until = lock_until
        # failed_attempts = 0: đánh dấu admin khóa (không mở được bằng email)
        user.failed_attempts = 0
        db.flush()
        return user

    @staticmethod
    def unlock_user(
        db: Session,
        user: User
    ) -> User:
        """
        Mở khóa tài khoản người dùng bằng cách xóa lock_until và reset failed_attempts.
        """
        user.lock_until = None
        user.failed_attempts = 0
        db.flush()
        return user

    @staticmethod
    def get_status_summary(db: Session) -> dict:
        """
        Đếm tổng số user và từng trạng thái (ACTIVE, LOCKED, UNVERIFIED) trong đúng 1 câu SQL.
        """
        now = datetime.utcnow()
        is_locked = and_(User.lock_until.isnot(None), User.lock_until > now)
        is_not_locked = or_(User.lock_until.is_(None), User.lock_until <= now)

        row = db.query(
            func.count(User.user_id).label("total"),
            func.coalesce(func.sum(case((is_locked, 1), else_=0)), 0).label("locked"),
            func.coalesce(
                func.sum(case((and_(User.is_verified.is_(True), is_not_locked), 1), else_=0)),
                0,
            ).label("active"),
            func.coalesce(
                func.sum(case((and_(User.is_verified.is_(False), is_not_locked), 1), else_=0)),
                0,
            ).label("unverified"),
        ).one()

        return {
            "total": int(row.total or 0),
            "active": int(row.active or 0),
            "locked": int(row.locked or 0),
            "unverified": int(row.unverified or 0),
        }
