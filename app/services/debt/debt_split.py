"""Đơn bán / nhập hàng ghi nợ: đã trả bao nhiêu, còn nợ bao nhiêu tới hiện tại (chỉ đọc)."""
from decimal import Decimal
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from app.models.debt_model import Debt
from app.models.debt_payment_model import DebtPayment
from app.models.transaction_model import Transaction


def get_debt_split(db: Session, user_id: int, transaction: Transaction) -> Dict[str, Any]:
    debts = (
        db.query(Debt)
        .filter(Debt.transaction_id == transaction.transaction_id, Debt.user_id == user_id)
        .all()
    )
    if not debts:
        return {"paid_amount": None, "remaining_debt": None, "payment_history": []}
    # Khoản nợ chỉ ghi phần chưa trả lúc mua, nên đã trả = tổng đơn - còn nợ (gồm cả tiền trả dần về sau)
    remaining = sum((Decimal(str(d.remaining_debt or 0)) for d in debts), Decimal(0))
    paid = max(Decimal(0), Decimal(str(transaction.total_amount or 0)) - remaining)
    return {
        "paid_amount": float(paid),
        "remaining_debt": float(remaining),
        "payment_history": _payment_history(db, transaction, debts),
    }


def _payment_history(db: Session, transaction: Transaction, debts: List[Debt]) -> List[Dict[str, Any]]:
    """Trả lúc mua + từng lần thu / trả nợ sau đó của đơn này. Rỗng nếu chưa có lần thu / trả nào."""
    payments = (
        db.query(DebtPayment)
        .filter(DebtPayment.debt_id.in_([d.debt_id for d in debts]))
        .order_by(DebtPayment.payment_date, DebtPayment.payment_id)
        .all()
    )
    if not payments:
        return []
    # Một phiếu thu trừ nhiều khoản nợ của cùng đơn thì gộp thành một dòng
    later: Dict[int, Dict[str, Any]] = {}
    for p in payments:
        row = later.setdefault(p.transaction_id, {"amount": 0.0, "paid_at": p.payment_date, "upfront": False})
        row["amount"] += float(p.amount or 0)
    owed_at_sale = sum((Decimal(str(d.original_amount or 0)) for d in debts), Decimal(0))
    upfront = Decimal(str(transaction.total_amount or 0)) - owed_at_sale
    first = [{"amount": float(upfront), "paid_at": transaction.transaction_date, "upfront": True}] if upfront > 0 else []
    return first + list(later.values())
