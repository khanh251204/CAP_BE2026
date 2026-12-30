"""Đơn bán / nhập hàng ghi nợ: đã trả bao nhiêu, còn nợ bao nhiêu tới hiện tại (chỉ đọc)."""
from decimal import Decimal
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.models.debt_model import Debt
from app.models.transaction_model import Transaction


def get_debt_split(db: Session, user_id: int, transaction: Transaction) -> Dict[str, Optional[float]]:
    debts = (
        db.query(Debt)
        .filter(Debt.transaction_id == transaction.transaction_id, Debt.user_id == user_id)
        .all()
    )
    if not debts:
        return {"paid_amount": None, "remaining_debt": None}
    # Khoản nợ chỉ ghi phần chưa trả lúc mua, nên đã trả = tổng đơn - còn nợ (gồm cả tiền trả dần về sau)
    remaining = sum((Decimal(str(d.remaining_debt or 0)) for d in debts), Decimal(0))
    paid = max(Decimal(0), Decimal(str(transaction.total_amount or 0)) - remaining)
    return {"paid_amount": float(paid), "remaining_debt": float(remaining)}
