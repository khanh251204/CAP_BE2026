from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, text

from app.configs.database import Base


class CheckedInvoice(Base):
    """
    Hóa đơn XML người dùng đã kiểm tra: để báo trùng và xem lại. Không lưu file gốc.
    """
    __tablename__ = "Checked_Invoice"
    __table_args__ = (UniqueConstraint("user_id", "file_hash", name="uq_checked_invoice_user_file"),)

    check_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, index=True)
    file_hash = Column(String(64), nullable=False)          # SHA-256 của file
    seller_tax_code = Column(String(20), nullable=True)
    form_no = Column(String(5), nullable=True)              # KHMSHDon
    symbol = Column(String(20), nullable=True)              # KHHDon
    invoice_no = Column(String(20), nullable=True)          # SHDon
    issued_date = Column(Date, nullable=True)
    total_amount = Column(Numeric(18, 2), nullable=True)
    level = Column(String(10), nullable=False)              # ok | review | serious
    result = Column(Text, nullable=False)                   # JSON trả cho app
    checked_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
