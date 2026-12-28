"""Công nợ của mọi cửa hàng cho trang quản trị. Chỉ đọc, không trả số điện thoại của khách / nhà cung cấp."""
from typing import Any, Dict, Optional

from fastapi import HTTPException, status as http_status
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.models.customer_model import Customer
from app.models.debt_model import Debt
from app.models.debt_payment_model import DebtPayment
from app.models.supplier_model import Supplier
from app.models.user_model import User
from app.services.admin_shop_service import paged, user_matches, user_view
from app.utils.vn_search import vn_ilike

OPEN = ("UNPAID", "PARTIAL")


def _item(debt: Debt) -> Dict[str, Any]:
    if debt.customer:
        partner = debt.customer.customer_name
    else:
        partner = debt.supplier.supplier_name if debt.supplier else None
    return {
        "debt_id": debt.debt_id, "user": user_view(debt.user), "partner_name": partner, "direction": debt.direction,
        "original_amount": float(debt.original_amount or 0), "remaining_amount": float(debt.remaining_debt or 0),
        "status": debt.status, "transaction_id": debt.transaction_id, "created_at": debt.created_at,
    }


class AdminDebtService:

    @staticmethod
    def _filtered(db: Session, *columns, search: Optional[str], direction: Optional[str], status: Optional[str]):
        q = (db.query(*columns).select_from(Debt).join(User, User.user_id == Debt.user_id)
             .outerjoin(Customer, Customer.customer_id == Debt.customer_id)
             .outerjoin(Supplier, Supplier.supplier_id == Debt.supplier_id))
        if direction:
            q = q.filter(Debt.direction == direction)
        if status:
            q = q.filter(Debt.status.in_(OPEN) if status == "OPEN" else Debt.status == status)
        if search and search.strip():
            term = search.strip()
            conditions = [user_matches(User, term), vn_ilike(Customer.customer_name, term), vn_ilike(Supplier.supplier_name, term)]
            if term.lstrip("#").isdecimal():
                conditions.append(Debt.debt_id == int(term.lstrip("#")))
            q = q.filter(or_(*conditions))
        return q

    @classmethod
    def list(cls, db: Session, page: int, limit: int, **filters) -> Dict[str, Any]:
        q = cls._filtered(db, Debt, **filters).order_by(Debt.created_at.desc(), Debt.debt_id.desc())
        return paged(q, page, limit, _item)

    @classmethod
    def summary(cls, db: Session, **filters) -> Dict[str, Any]:
        def remaining(direction):
            return func.sum(case((Debt.direction == direction, Debt.remaining_debt), else_=0))

        total, open_count, receivable, payable = cls._filtered(
            db, func.count(Debt.debt_id), func.sum(case((Debt.status.in_(OPEN), 1), else_=0)),
            remaining("RECEIVABLE"), remaining("PAYABLE"), **filters,
        ).one()
        return {"total": int(total or 0), "open": int(open_count or 0),
                "receivable_remaining": float(receivable or 0), "payable_remaining": float(payable or 0)}

    @staticmethod
    def detail(db: Session, debt_id: int) -> Dict[str, Any]:
        debt = db.get(Debt, debt_id)
        if not debt:
            raise HTTPException(http_status.HTTP_404_NOT_FOUND, "Không tìm thấy khoản nợ này.")
        rows = (db.query(DebtPayment).filter(DebtPayment.debt_id == debt_id)
                .order_by(DebtPayment.payment_date.desc(), DebtPayment.payment_id.desc()).all())
        return {**_item(debt), "payments": [
            {"payment_id": p.payment_id, "amount": float(p.amount or 0), "payment_date": p.payment_date, "note": p.note}
            for p in rows
        ]}
