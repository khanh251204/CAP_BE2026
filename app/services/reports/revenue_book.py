"""
Sổ doanh thu bán hàng hóa, dịch vụ (mẫu S1a-HKD).

Doanh thu = tiền các đơn bán trong kỳ, tính ngày bán, kể cả khách chưa trả: cùng số với Doanh thu ở màn Báo cáo.
Thu nợ không tính lại. Khoản "khách ghi nợ" không kèm đơn bán được báo riêng để chủ quán tự xem.
"""
from collections import OrderedDict, defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.configs.revenue_book_config import (
    FORM_BASIS, FORM_CODE, FORM_TITLE, NEAR_RATIO, SIGNER_TITLE, threshold_for,
)
from app.models.intent_model import Intent
from app.models.transactionDetail_model import TransactionDetail
from app.models.transaction_model import Transaction
from app.services.period_service import PeriodService

SALE = "ban_hang"
DEBT_ONLY = ("ghi_no_khach_hang", "ghi_no_phai_thu", "khach_ghi_no")
PERIOD_TYPES = ("MONTH", "QUARTER", "YEAR")
MAX_ITEMS = 3


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _qty(value) -> str:
    text = f"{Decimal(str(value or 0)):f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text).replace(".", ",")


class RevenueBook:
    @classmethod
    def build(cls, db: Session, user_id: int, period_params: Dict[str, Any], group: str = "day") -> Dict[str, Any]:
        if str(period_params.get("period_type") or "").upper() not in PERIOD_TYPES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Sổ doanh thu chỉ xem theo tháng, quý hoặc năm.")
        period = PeriodService.resolve_period(**period_params)
        start, end, year = period["start_datetime"], period["end_datetime"], period["year"]

        sales = (
            db.query(Transaction.transaction_id, Transaction.transaction_date, Transaction.total_amount)
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(Transaction.user_id == user_id, Intent.intent_name == SALE, Transaction.transaction_date.between(start, end))
            .order_by(Transaction.transaction_date, Transaction.transaction_id)
            .all()
        )
        rows = cls._by_day(sales) if group == "day" else cls._by_sale(db, user_id, start, end, sales)
        debt_count, debt_total = cls._sum(db, user_id, DEBT_ONLY, start, end)
        return {
            "form": {"code": FORM_CODE, "basis": FORM_BASIS, "title": FORM_TITLE, "signer_title": SIGNER_TITLE},
            "period": {
                "type": period["period_type"], "label": cls._label(period), "year": year,
                "start": period["period_start"].isoformat(), "end": period["period_end"].isoformat(),
            },
            "group": group,
            "rows": rows,
            "sale_count": len(sales),
            "total": sum((_money(s.total_amount) for s in sales), Decimal("0.00")),
            "debt_only": {"count": debt_count, "total": debt_total},
            "year_progress": cls._year_progress(db, user_id, year),
        }

    @staticmethod
    def _label(period: Dict[str, Any]) -> str:
        if period["period_type"] == "MONTH":
            return f"Tháng {period['month']}/{period['year']}"
        if period["period_type"] == "QUARTER":
            return f"Quý {period['quarter']}/{period['year']}"
        return f"Năm {period['year']}"

    @staticmethod
    def _by_day(sales) -> List[Dict[str, Any]]:
        days: "OrderedDict[str, List[Decimal]]" = OrderedDict()
        for s in sales:
            days.setdefault(s.transaction_date.date().isoformat(), []).append(_money(s.total_amount))
        return [
            {"date": d, "description": f"Doanh thu bán hàng trong ngày ({len(v)} đơn)", "amount": sum(v), "transaction_id": None}
            for d, v in days.items()
        ]

    @staticmethod
    def _by_sale(db: Session, user_id: int, start: datetime, end: datetime, sales) -> List[Dict[str, Any]]:
        items = defaultdict(list)
        details = (
            db.query(TransactionDetail.transaction_id, TransactionDetail.product_name, TransactionDetail.quantity, TransactionDetail.unit)
            .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(Transaction.user_id == user_id, Intent.intent_name == SALE, Transaction.transaction_date.between(start, end))
            .order_by(TransactionDetail.detail_id)
        )
        for d in details:
            if d.product_name:
                items[d.transaction_id].append(f"{_qty(d.quantity)} {d.unit or ''} {d.product_name}".replace("  ", " "))
        rows = []
        for s in sales:
            names = items.get(s.transaction_id, [])
            text = "Bán " + ", ".join(names[:MAX_ITEMS]) if names else "Bán hàng"
            if len(names) > MAX_ITEMS:
                text += f" và {len(names) - MAX_ITEMS} món khác"
            rows.append({
                "date": s.transaction_date.date().isoformat(), "description": text,
                "amount": _money(s.total_amount), "transaction_id": s.transaction_id,
            })
        return rows

    @staticmethod
    def _sum(db: Session, user_id: int, intents, start: datetime, end: datetime):
        count, total = (
            db.query(func.count(Transaction.transaction_id), func.coalesce(func.sum(Transaction.total_amount), 0))
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(Transaction.user_id == user_id, Intent.intent_name.in_(intents), Transaction.transaction_date.between(start, end))
            .one()
        )
        return count, _money(total)

    @classmethod
    def _year_progress(cls, db: Session, user_id: int, year: int) -> Dict[str, Any]:
        """level: none (không có ngưỡng cho năm đó) | ok | near (từ 80%) | over (vượt, đúng bằng ngưỡng vẫn chưa vượt)."""
        whole = PeriodService.resolve_period(period_type="YEAR", year=year)
        _, total = cls._sum(db, user_id, (SALE,), whole["start_datetime"], whole["end_datetime"])
        rule = threshold_for(year)
        if not rule:
            return {"year": year, "total": total, "threshold": None, "basis": None, "level": "none"}
        limit = rule["amount"]
        level = "over" if total > limit else "near" if total >= limit * NEAR_RATIO else "ok"
        return {"year": year, "total": total, "threshold": limit, "basis": rule["basis"], "level": level}
