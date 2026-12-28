from datetime import datetime

from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, text

from app.configs.database import Base


class AIUsageDaily(Base):
    """
    Số câu AI đã dùng mỗi ngày của một quán (một dòng / quán / ngày, ngày theo giờ Việt Nam).
    `user_id` là chủ quán (chủ sổ): câu của nhân viên tính chung vào chủ.
    """

    __tablename__ = "AI_Usage_Daily"

    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True)
    usage_date = Column(Date, primary_key=True)
    used_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    updated_at = Column(DateTime, nullable=False, default=datetime.now, server_default=text("CURRENT_TIMESTAMP"))
