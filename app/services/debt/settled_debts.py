"""Chi tiết giao dịch thu nợ khách / trả nợ nhà cung cấp: trừ vào khoản nợ nào, còn nợ bao nhiêu (chỉ đọc)."""
from decimal import Decimal
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.models.debt_model import Debt
from app.models.debt_payment_model import DebtPayment
from app.models.transaction_model import Transaction


def _describe(source: Optional[Transaction]) -> Optional[str]:
    """Hàng đã mua nợ ("2 lon Coca, 1 gói Mì"); nợ ghi tay không có hàng thì lấy nội dung lúc ghi."""
    if source is None:
        return None
    goods = [
        " ".join(p for p in (f"{float(d.quantity or 0):g}", d.unit, d.product_name) if p)
        for d in source.transaction_detail
        if d.product_name
    ]
    return ", ".join(goods) or source.note or source.input_text or None


def get_settled_debts(
    db: Session, user_id: int, transaction: Transaction, intent_name: Optional[str]
) -> Dict[str, Any]:
    intent = str(intent_name or "")
    if intent.startswith("thu_no"):
        direction, partner_column, partner_id = "RECEIVABLE", Debt.customer_id, transaction.customer_id
    elif intent.startswith("tra_no"):
        direction, partner_column, partner_id = "PAYABLE", Debt.supplier_id, transaction.supplier_id
    else:
        return {"settled_debts": [], "partner_remaining_debt": None}

    # Khoản nợ đã xoá mềm vẫn hiện: tiền đã thu / trả thật nên lịch sử không được mất
    payments = (
        db.query(DebtPayment)
        .join(Debt, Debt.debt_id == DebtPayment.debt_id)
        .options(
            joinedload(DebtPayment.debt)
            .joinedload(Debt.transaction)
            .joinedload(Transaction.transaction_detail)
        )
        .filter(DebtPayment.transaction_id == transaction.transaction_id, Debt.user_id == user_id)
        .order_by(DebtPayment.payment_id)
        .execution_options(include_deleted=True)
        .all()
    )

    # Còn nợ ngay sau lần này = còn nợ hiện tại + các lần thu / trả sau đó
    settled = []
    for p in payments:
        later = (
            db.query(func.coalesce(func.sum(DebtPayment.amount), 0))
            .filter(DebtPayment.debt_id == p.debt_id, DebtPayment.payment_id > p.payment_id)
            .scalar()
        )
        debt = p.debt
        remaining_after = Decimal(str(debt.remaining_debt or 0)) + Decimal(str(later or 0))
        debt_date = debt.transaction.transaction_date if debt.transaction else debt.created_at
        settled.append({
            "debt_id": debt.debt_id,
            "amount": float(p.amount),
            "original_amount": float(debt.original_amount or 0),
            "remaining_after": float(remaining_after),
            "debt_date": debt_date.isoformat() if debt_date else None,
            "description": _describe(debt.transaction),
        })

    remaining = None
    if partner_id is not None:
        remaining = float(
            db.query(func.coalesce(func.sum(Debt.remaining_debt), 0))
            .filter(
                Debt.user_id == user_id,
                partner_column == partner_id,
                Debt.direction == direction,
            )
            .scalar()
            or 0
        )
    return {"settled_debts": settled, "partner_remaining_debt": remaining}
