"""
Giá vốn bán hàng của nhiều cửa hàng trong một lượt (thẻ tổng của Admin).

Cùng cách tính FIFO với báo cáo từng cửa hàng (`get_product_sales_breakdown`), chỉ khác là
dữ liệu của mọi cửa hàng được nạp bằng một số truy vấn cố định thay vì lặp từng cửa hàng.
"""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Tuple

from sqlalchemy.orm import Session

from app.models.intent_model import Intent
from app.models.transactionDetail_model import TransactionDetail
from app.models.transaction_model import Transaction
from app.models.user_model import User
from app.services.reports.fifo_cost import compute_fifo, load_fifo_rows, load_price_lines, pick_price
from app.services.reports.sales_purchase_report import (
    allocate_line_cogs,
    compute_bom_costs,
    load_bom_inputs,
    sale_tx_qty,
)


def bulk_sale_cogs(
    db: Session, periods: Dict[int, Tuple[datetime, datetime]]
) -> Dict[int, Tuple[str, bool, Dict[int, Decimal]]]:
    """
    periods: {user_id: (từ, đến)}.
    Trả về {user_id: (loại hình, có dòng bán trong kỳ, {transaction_id: giá vốn})}.
    """
    if not periods:
        return {}
    user_ids = list(periods)

    business_types = {
        user_id: (business_type or "RESELLER").upper()
        for user_id, business_type in db.query(User.user_id, User.business_type)
        .filter(User.user_id.in_(user_ids))
        .all()
    }

    rows = (
        db.query(
            Transaction.user_id,
            Transaction.transaction_date,
            TransactionDetail.transaction_id,
            TransactionDetail.product_id,
            TransactionDetail.quantity,
        )
        .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
        .join(Intent, Transaction.intent_id == Intent.intent_id)
        .filter(
            Transaction.user_id.in_(user_ids),
            Intent.intent_name == "ban_hang",
            Transaction.transaction_date >= min(start for start, _ in periods.values()),
            Transaction.transaction_date <= max(end for _, end in periods.values()),
        )
        .all()
    )
    sale_rows: Dict[int, List] = defaultdict(list)
    for row in rows:
        start, end = periods[row.user_id]
        if start <= row.transaction_date <= end:
            sale_rows[row.user_id].append(row)

    product_ids = {r.product_id for user_rows in sale_rows.values() for r in user_rows if r.product_id}
    service_ids = [u for u in sale_rows if business_types.get(u, "RESELLER") == "SERVICE"]
    fifo_rows = load_fifo_rows(db, list(sale_rows), product_ids, service_ids)
    price_lines = load_price_lines(db, list(sale_rows), product_ids)
    bom_inputs = load_bom_inputs(db, sale_rows)

    result: Dict[int, Tuple[str, bool, Dict[int, Decimal]]] = {}
    for user_id, (_, end) in periods.items():
        business_type = business_types.get(user_id, "RESELLER")
        user_rows = sale_rows.get(user_id, [])
        fifo = compute_fifo(
            fifo_rows.get(user_id), (r.product_id for r in user_rows), untracked_sales=business_type == "SERVICE"
        )
        tx_cogs: Dict[int, Decimal] = {}
        # Món có định mức (BOM): giá vốn = giá vốn FIFO của phiếu xuất nguyên liệu (giống báo cáo từng cửa hàng)
        material_cost = compute_bom_costs(user_rows, sale_tx_qty(user_rows), fifo, bom_inputs.get(user_id))
        line_costs = allocate_line_cogs(
            user_rows, fifo, lambda pid: pick_price(price_lines.get((user_id, pid), []), end), material_cost
        )
        for row, cost in zip(user_rows, line_costs):
            if cost is not None:
                tx_cogs[row.transaction_id] = tx_cogs.get(row.transaction_id, Decimal("0")) + cost
        result[user_id] = (business_type, bool(user_rows), tx_cogs)
    return result
