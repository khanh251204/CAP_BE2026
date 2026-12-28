from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, text

from app.configs.database import Base


class UserDataConsent(Base):
    """
    Nhật ký đồng ý / rút lại việc gửi dữ liệu cho dịch vụ AI. Chỉ thêm dòng, không sửa: dòng mới nhất là hiện trạng,
    các dòng cũ là bằng chứng người dùng đã đồng ý bản nào, lúc nào.
    """
    __tablename__ = "User_Data_Consent"

    consent_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, index=True)
    policy_version = Column(String(20), nullable=False)
    granted = Column(Boolean, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
