from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects import mysql

from app.configs.database import Base


class ChatMessage(Base):
    """Tin nhắn trong cửa hàng của một chủ. Người nhận trống = nhắn vào nhóm chung."""
    __tablename__ = "Chat_Message"
    __table_args__ = (
        # Gửi lại do mất mạng thì không thành hai tin
        UniqueConstraint("sender_user_id", "client_id", name="uq_Chat_Message_sender_client"),
        Index("ix_Chat_Message_owner_message", "owner_user_id", "message_id"),
    )

    message_id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False)
    sender_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False)
    recipient_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=True, index=True)
    # Mã app tự đặt cho mỗi tin
    client_id = Column(String(40), nullable=False)
    content = Column(String(1000), nullable=False)
    created_at = Column(DateTime, nullable=False)


class ChatRead(Base):
    """Mỗi người đã đọc đến tin nào trong từng cuộc chat. peer_user_id = 0 là nhóm chung."""
    __tablename__ = "Chat_Read"

    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True)
    peer_user_id = Column(Integer, primary_key=True, autoincrement=False)
    last_read_id = Column(Integer, nullable=False)


class ChatReaction(Base):
    """Icon mỗi người thả vào một tin. Bỏ icon thì để trống chứ không xóa dòng, để worker khác thấy có thay đổi."""
    __tablename__ = "Chat_Reaction"
    __table_args__ = (Index("ix_Chat_Reaction_owner_updated", "owner_user_id", "updated_at"),)

    message_id = Column(Integer, ForeignKey("Chat_Message.message_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False)
    reaction = Column(String(10), nullable=True)
    # Cần tới phần triệu giây: bấm đổi icon nhiều lần trong một giây vẫn phân biệt được
    updated_at = Column(DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql"), nullable=False)


class ChatPresence(Base):
    """Lần cuối người này mở app. Chỉ ghi với người đang ở cửa hàng có nhân viên."""
    __tablename__ = "Chat_Presence"

    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    last_seen_at = Column(DateTime, nullable=False)


class ChatAttachment(Base):
    """Ảnh / video của một tin. Tệp nằm trên ổ đĩa máy chủ tới expires_at, sau đó chỉ còn trên điện thoại."""
    __tablename__ = "Chat_Attachment"
    __table_args__ = (Index("ix_Chat_Attachment_owner_expires", "owner_user_id", "expires_at"),)

    message_id = Column(Integer, ForeignKey("Chat_Message.message_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    owner_user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)       # image | video
    file_name = Column(String(64), nullable=False)
    mime = Column(String(30), nullable=False)
    size = Column(Integer, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    expires_at = Column(DateTime, nullable=False)
