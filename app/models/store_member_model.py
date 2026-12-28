from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, text

from app.configs.database import Base


class StoreMember(Base):
    """
    Nhân viên trong cửa hàng của một chủ. Mỗi người chỉ thuộc một cửa hàng; xóa dòng là hết quyền vào.
    Dữ liệu cửa hàng vẫn gắn user_id của chủ, nhân viên dùng chung chứ không có bản riêng.
    """
    __tablename__ = "Store_Member"

    member_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, unique=True)
    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, index=True)
    # PENDING: đã nhập mã, chờ chủ duyệt, chưa xem được gì | ACTIVE
    status = Column(String(10), nullable=False)
    # Nhóm quyền chủ bật thêm, JSON, vd ["purchase", "debt"] (configs/store_roles.py)
    granted_groups = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))


class StoreInvite(Base):
    """Mã mời 6 số đang dùng của một chủ. Tạo mã mới thì thay mã cũ."""
    __tablename__ = "Store_Invite"

    invite_id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, unique=True)
    code = Column(String(6), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
