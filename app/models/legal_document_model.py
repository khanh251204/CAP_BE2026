from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects import mysql

from app.configs.database import Base


class LegalDocument(Base):
    """Từng bản của một loại điều khoản. Đã đăng thì không sửa, không xóa: đó là nội dung người dùng đã đồng ý."""
    __tablename__ = "Legal_Document"
    __table_args__ = (UniqueConstraint("doc_type", "version", name="uq_Legal_Document_type_version"),)

    document_id = Column(Integer, primary_key=True, autoincrement=True)
    doc_type = Column(String(30), nullable=False)
    version = Column(String(20), nullable=False)
    title = Column(String(200), nullable=False)
    content = Column(Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), nullable=False)
    change_note = Column(String(500), nullable=True)
    # DRAFT | PUBLISHED. Bản đang áp dụng = bản đã đăng có ngày hiệu lực gần nhất đã tới
    status = Column(String(10), nullable=False)
    effective_at = Column(DateTime, nullable=True)
    published_at = Column(DateTime, nullable=True)
    published_by = Column(Integer, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class LegalConsent(Base):
    """Nhật ký đồng ý / rút lại theo từng mục đích. Chỉ thêm dòng, dòng mới nhất là hiện trạng."""
    __tablename__ = "Legal_Consent"
    __table_args__ = (Index("ix_Legal_Consent_user_purpose", "user_id", "purpose"),)

    consent_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False)
    document_id = Column(Integer, ForeignKey("Legal_Document.document_id"), nullable=False, index=True)
    purpose = Column(String(30), nullable=False)
    granted = Column(Boolean, nullable=False)
    created_at = Column(DateTime, nullable=False)
