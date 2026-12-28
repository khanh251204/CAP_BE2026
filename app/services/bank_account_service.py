"""Tài khoản ngân hàng nhận tiền qua mã QR, và sổ quỹ ngân hàng ghi các khoản chuyển khoản."""
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.models.receiving_bank_account_model import ReceivingBankAccount
from app.repositories.account_repository import AccountRepository
from app.schemas.bank_account_schema import BankAccountRequest

LEDGER_NAMES = {"CASH": "Tiền mặt", "BANK": "Tài khoản ngân hàng"}

# Các lệnh có tiền khách trả vào
MONEY_IN_INTENTS = {"ban_hang", "thu_no_khach", "thu_no_khach_hang"}


class BankAccountService:

    @staticmethod
    def ledger_account_id(db: Session, user_id: int, account_type: str = "BANK") -> int:
        """Sổ quỹ CASH / BANK của user, chưa có thì tạo. Hàm tạo có commit nên gọi trước khi mở giao dịch."""
        account = AccountRepository.get_by_type(db=db, user_id=user_id, account_type=account_type)
        if not account:
            account = AccountRepository.create(
                db=db, user_id=user_id, account_name=LEDGER_NAMES[account_type], account_type=account_type
            )
        return account.account_id

    @staticmethod
    def payment_account_id(db: Session, user_id: int, account_id: Optional[int], payment_method: Optional[str]) -> int:
        """Sổ quỹ ghi khoản thu / trả nợ: account_id nếu app gửi, không thì theo tiền mặt / chuyển khoản."""
        if account_id is not None:
            return account_id
        return BankAccountService.ledger_account_id(db, user_id, "BANK" if payment_method == "transfer" else "CASH")

    @staticmethod
    def apply_transfer(db: Session, user_id: int, intent: str, payment_method: Optional[str], payload: Dict[str, Any]) -> None:
        """Khách chuyển khoản thì tiền vào sổ quỹ ngân hàng, không vào tiền mặt."""
        if payment_method == "transfer" and intent in MONEY_IN_INTENTS:
            payload["account_id"] = BankAccountService.ledger_account_id(db, user_id)

    @staticmethod
    def get(db: Session, user_id: int) -> Optional[Dict[str, Any]]:
        row = db.query(ReceivingBankAccount).filter(ReceivingBankAccount.user_id == user_id).first()
        return BankAccountService._view(db, row) if row else None

    @staticmethod
    def save(db: Session, user_id: int, data: BankAccountRequest) -> Dict[str, Any]:
        row = db.query(ReceivingBankAccount).filter(ReceivingBankAccount.user_id == user_id).first()
        now = datetime.now()
        if not row:
            row = ReceivingBankAccount(user_id=user_id, created_at=now)
            db.add(row)
        for field, value in data.model_dump().items():
            setattr(row, field, value)
        row.updated_at = now
        db.commit()
        BankAccountService.ledger_account_id(db, user_id)
        return BankAccountService._view(db, row)

    @staticmethod
    def delete(db: Session, user_id: int) -> None:
        db.query(ReceivingBankAccount).filter(ReceivingBankAccount.user_id == user_id).delete()
        db.commit()

    @staticmethod
    def _view(db: Session, row: ReceivingBankAccount) -> Dict[str, Any]:
        ledger = AccountRepository.get_by_type(db=db, user_id=row.user_id, account_type="BANK")
        return {
            "bank_bin": row.bank_bin,
            "bank_name": row.bank_name,
            "account_number": row.account_number,
            "account_holder": row.account_holder,
            "account_id": ledger.account_id if ledger else None,
        }
