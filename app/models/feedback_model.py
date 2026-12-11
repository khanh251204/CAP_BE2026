from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, SmallInteger, String, Text, text

from app.configs.database import Base


class Feedback(Base):
    """
    Đánh giá / góp ý người dùng gửi từ app (màn "Góp ý & đánh giá").

    rating:   1..5 sao
    category: BUG | FEATURE | AI_VOICE | UX | OTHER
    status:   NEW (mới) | IN_PROGRESS (đang xử lý) | RESOLVED (đã xử lý) | CLOSED (đóng, không xử lý)
    """
    __tablename__ = "Feedback"

    feedback_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, index=True)

    rating = Column(SmallInteger, nullable=False)
    category = Column(String(20), nullable=False, default="OTHER")
    title = Column(String(150), nullable=True)
    message = Column(Text, nullable=False)
    contact = Column(String(150), nullable=True)
    # Hình gửi kèm: JSON text danh sách link Cloudinary (tối đa 3), NULL = không có hình
    image_urls = Column(Text, nullable=True)

    status = Column(String(20), nullable=False, default="NEW", server_default="NEW", index=True)
    admin_note = Column(Text, nullable=True)
    handled_by = Column(Integer, ForeignKey("User.user_id", ondelete="SET NULL"), nullable=True)
    handled_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.now,
                        server_default=text("CURRENT_TIMESTAMP"), index=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now,
                        server_default=text("CURRENT_TIMESTAMP"))
