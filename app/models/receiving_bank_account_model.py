from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, text

from app.configs.database import Base


class ReceivingBankAccount(Base):
    """
    Tài khoản ngân hàng in trên mã QR nhận tiền của cửa hàng, mỗi user một tài khoản.
    Để bảng riêng (không thêm cột vào Store): DB chưa chạy migration thì chỉ phần QR lỗi, đăng nhập vẫn chạy.
    """
    __tablename__ = "Receiving_Bank_Account"

    receiving_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, unique=True)
    bank_bin = Column(String(6), nullable=False)          # mã ngân hàng Napas, vd 970436
    bank_name = Column(String(50), nullable=False)        # tên ngắn để hiện, vd Vietcombank
    account_number = Column(String(19), nullable=False)
    account_holder = Column(String(100), nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    updated_at = Column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
