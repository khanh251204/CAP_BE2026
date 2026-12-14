"""
Giá vốn hàng bán theo FIFO (nhập trước – xuất trước).

Đi lần lượt sổ kho (Inventory_Transaction) của từng sản phẩm:
- IN của giao dịch mua/nhập hàng  -> tạo lô với giá nhập của giao dịch đó.
- IN khác (nhập kho nội bộ, tồn đầu), ADJUSTMENT tăng -> tạo lô, giá = giá nhập gần nhất.
- OUT của giao dịch bán hàng      -> lấy hàng từ lô cũ nhất, ghi giá vốn cho giao dịch bán.
- OUT khác (xuất kho nội bộ), DAMAGE, ADJUSTMENT giảm -> lấy hàng từ lô cũ nhất, không tính giá vốn bán.
Hết lô mà vẫn xuất -> phần thiếu tính theo giá nhập gần nhất.

Ví dụ: nhập 10 lon x 8.000đ, nhập 10 lon x 10.000đ, bán 10 lon -> giá vốn 80.000đ;
bán tiếp 10 lon -> 100.000đ (cộng dồn 180.000đ).
"""
from bisect import bisect_right
from collections import defaultdict, deque
from decimal import Decimal
from typing import Dict, Iterable, List, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.intent_model import Intent
from app.models.inventory_model import InventoryTransaction
from app.models.transactionDetail_model import TransactionDetail
from app.models.transaction_model import Transaction

PURCHASE_INTENTS = ("mua_hang", "nhap_hang")
SALE_INTENTS = ("ban_hang",)
ZERO = Decimal("0")


def _dec(v) -> Decimal:
    return Decimal(str(v)) if v is not None else ZERO


class _PriceHistory:
    """Giá nhập theo thời gian của một sản phẩm — dùng cho lô không có giá nhập."""

    def __init__(self, points: List[Tuple]):
        self.points = sorted(points, key=lambda p: p[0])
        self.times = [p[0] for p in self.points]

    def at(self, when) -> Decimal:
        if not self.points:
            return ZERO
        if when is None:
            return self.points[-1][1]
        idx = bisect_right(self.times, when) - 1
        # Chưa từng nhập trước thời điểm này -> lấy giá nhập sớm nhất
        return self.points[idx][1] if idx >= 0 else self.points[0][1]


def load_fifo_rows(db: Session, user_ids: List[int], product_ids: Iterable[int], untracked_user_ids=()) -> Dict[int, Dict]:
    """
    Nạp dữ liệu FIFO của nhiều cửa hàng bằng số truy vấn cố định, gom theo user_id.
    untracked_user_ids: cửa hàng mô hình SERVICE, cần thêm các dòng bán để xuất ảo.
    """
    product_ids = [p for p in set(product_ids) if p]
    data: Dict[int, Dict] = {
        uid: {"purchases": [], "sale_tx_ids": set(), "ledger": [], "sales": []} for uid in user_ids
    }
    if not product_ids or not data:
        return data
    ids = list(data)

    def detail_totals(intents, users):
        """Số lượng và thành tiền của từng (giao dịch, sản phẩm)."""
        return (
            db.query(
                Transaction.user_id,
                TransactionDetail.transaction_id,
                TransactionDetail.product_id,
                Transaction.transaction_date,
                func.sum(TransactionDetail.subtotal),
                func.sum(TransactionDetail.quantity),
            )
            .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(
                Transaction.user_id.in_(users),
                Intent.intent_name.in_(intents),
                TransactionDetail.product_id.in_(product_ids),
            )
            .group_by(
                Transaction.user_id,
                TransactionDetail.transaction_id,
                TransactionDetail.product_id,
                Transaction.transaction_date,
            )
            .all()
        )

    for uid, *row in detail_totals(PURCHASE_INTENTS, ids):
        data[uid]["purchases"].append(row)

    # Giao dịch bán (để biết OUT nào là bán hàng)
    for uid, tx_id in (
        db.query(Transaction.user_id, Transaction.transaction_id)
        .join(Intent, Transaction.intent_id == Intent.intent_id)
        .filter(Transaction.user_id.in_(ids), Intent.intent_name.in_(SALE_INTENTS))
        .all()
    ):
        data[uid]["sale_tx_ids"].add(tx_id)

    for row in (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.user_id.in_(ids),
            InventoryTransaction.product_id.in_(product_ids),
        )
        .order_by(
            InventoryTransaction.product_id,
            InventoryTransaction.created_at,
            InventoryTransaction.inventory_transaction_id,
        )
        .all()
    ):
        data[row.user_id]["ledger"].append(row)

    untracked = [uid for uid in untracked_user_ids if uid in data]
    if untracked:
        for uid, *row in detail_totals(SALE_INTENTS, untracked):
            data[uid]["sales"].append(row)
    return data


def fifo_sale_costs(
    db: Session, user_id: int, product_ids: Iterable[int], untracked_sales: bool = False
) -> Dict[Tuple[int, int], Tuple[Decimal, Decimal]]:
    """
    Trả về {(transaction_id bán, product_id): (số lượng đã xuất kho, giá vốn FIFO)}.
    Chỉ tính trên dữ liệu của user (multi-tenant).

    untracked_sales=True (mô hình SERVICE): bán hàng không tạo OUT trong sổ kho, nhưng mua hàng vẫn tạo IN.
    Khi đó mỗi lần bán được coi là một lần xuất kho tại thời điểm giao dịch để lấy hàng từ lô cũ nhất.
    """
    product_ids = [p for p in set(product_ids) if p]
    if not product_ids:
        return {}
    data = load_fifo_rows(db, [user_id], product_ids, [user_id] if untracked_sales else [])
    return compute_fifo(data[user_id], product_ids, untracked_sales)


def compute_fifo(
    data: Dict, product_ids: Iterable[int], untracked_sales: bool = False
) -> Dict[Tuple[int, int], Tuple[Decimal, Decimal]]:
    """Phép tính FIFO trên dữ liệu đã nạp của một cửa hàng (xem `load_fifo_rows`)."""
    wanted = {p for p in product_ids if p}
    if not wanted:
        return {}

    # Giá nhập của từng giao dịch mua: (transaction_id, product_id) -> đơn giá bình quân trong giao dịch
    purchase_price: Dict[Tuple[int, int], Decimal] = {}
    history_points: Dict[int, List[Tuple]] = defaultdict(list)
    for tx_id, pid, tx_date, subtotal, qty in data["purchases"]:
        qty_d = _dec(qty)
        if pid not in wanted or qty_d <= 0:
            continue
        price = _dec(subtotal) / qty_d
        purchase_price[(tx_id, pid)] = price
        history_points[pid].append((tx_date, price))
    histories = {pid: _PriceHistory(pts) for pid, pts in history_points.items()}

    sale_tx_ids = data["sale_tx_ids"]
    ledger = [row for row in data["ledger"] if row.product_id in wanted]

    # Dòng thời gian của từng sản phẩm: (thời điểm, thứ tự, loại, dữ liệu)
    events: List[Tuple] = [(row.product_id, row.created_at, 0, row.inventory_transaction_id, row) for row in ledger]
    if untracked_sales:
        sold_out = {
            (row.transaction_id, row.product_id)
            for row in ledger
            if row.inventory_type == "OUT" and row.transaction_id in sale_tx_ids
        }
        for tx_id, pid, tx_date, _, qty in data["sales"]:
            if pid in wanted and (tx_id, pid) not in sold_out and _dec(qty) > 0:
                # Cùng thời điểm thì sổ kho (nhập) đi trước lần bán ảo
                events.append((pid, tx_date, 1, tx_id, (tx_id, _dec(qty))))
    events.sort(key=lambda e: (e[0], e[1] is None, e[1] or 0, e[2], e[3]))

    result: Dict[Tuple[int, int], Tuple[Decimal, Decimal]] = {}
    lots: Dict[int, deque] = defaultdict(deque)  # product_id -> deque([qty, unit_cost])

    def take(pid: int, qty: Decimal, when) -> Decimal:
        """Lấy qty từ lô cũ nhất, trả về tổng giá vốn."""
        cost = ZERO
        queue = lots[pid]
        while qty > 0 and queue:
            lot = queue[0]
            used = min(qty, lot[0])
            cost += used * lot[1]
            lot[0] -= used
            qty -= used
            if lot[0] <= 0:
                queue.popleft()
        if qty > 0:
            # Xuất quá số lô ghi nhận được (thiếu dữ liệu nhập) -> giá nhập gần nhất
            history = histories.get(pid)
            cost += qty * (history.at(when) if history else ZERO)
        return cost

    def add(pid: int, qty: Decimal, unit_cost: Decimal) -> None:
        if qty > 0:
            lots[pid].append([qty, unit_cost])

    for pid, when, kind, _, row in events:
        if kind == 1:
            # Bán không qua sổ kho (SERVICE) -> xuất ảo tại thời điểm bán
            tx_id, qty = row
            cost = take(pid, qty, when)
            prev_qty, prev_cost = result.get((tx_id, pid), (ZERO, ZERO))
            result[(tx_id, pid)] = (prev_qty + qty, prev_cost + cost)
            continue

        pid = row.product_id
        qty = _dec(row.quantity)
        history = histories.get(pid)
        fallback = history.at(row.created_at) if history else ZERO

        if row.inventory_type == "IN":
            add(pid, qty, purchase_price.get((row.transaction_id, pid), fallback))
        elif row.inventory_type == "ADJUSTMENT":
            delta = _dec(row.quantity_after) - _dec(row.quantity_before)
            if delta > 0:
                add(pid, delta, fallback)
            elif delta < 0:
                take(pid, -delta, row.created_at)
        elif row.inventory_type == "OUT" and row.transaction_id in sale_tx_ids:
            cost = take(pid, qty, row.created_at)
            key = (row.transaction_id, pid)
            prev_qty, prev_cost = result.get(key, (ZERO, ZERO))
            result[key] = (prev_qty + qty, prev_cost + cost)
        else:  # OUT nội bộ, DAMAGE
            take(pid, qty, row.created_at)

    return result


def latest_purchase_price(db: Session, user_id: int, product_id: int, end_dt) -> Decimal:
    """Giá nhập gần nhất tới end_dt (không có thì giá nhập gần nhất bất kỳ) — cho phần bán không qua sổ kho."""
    base = (
        db.query(TransactionDetail.unit_price)
        .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
        .join(Intent, Transaction.intent_id == Intent.intent_id)
        .filter(
            Transaction.user_id == user_id,
            Intent.intent_name.in_(PURCHASE_INTENTS),
            TransactionDetail.product_id == product_id,
        )
        .order_by(Transaction.transaction_date.desc(), TransactionDetail.detail_id.desc())
    )
    row = base.filter(Transaction.transaction_date <= end_dt).first() or base.first()
    return _dec(row[0]) if row and row[0] is not None else ZERO


def load_price_lines(db: Session, user_ids: List[int], product_ids: Iterable[int]) -> Dict[Tuple[int, int], List[Tuple]]:
    """Bản nạp một lượt của `latest_purchase_price`: {(user_id, product_id): [(ngày, đơn giá)] mới nhất trước}."""
    product_ids = [p for p in set(product_ids) if p]
    lines: Dict[Tuple[int, int], List[Tuple]] = defaultdict(list)
    if not product_ids or not user_ids:
        return lines
    for uid, pid, tx_date, price in (
        db.query(
            Transaction.user_id,
            TransactionDetail.product_id,
            Transaction.transaction_date,
            TransactionDetail.unit_price,
        )
        .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
        .join(Intent, Transaction.intent_id == Intent.intent_id)
        .filter(
            Transaction.user_id.in_(user_ids),
            Intent.intent_name.in_(PURCHASE_INTENTS),
            TransactionDetail.product_id.in_(product_ids),
        )
        .order_by(Transaction.transaction_date.desc(), TransactionDetail.detail_id.desc())
        .all()
    ):
        lines[(uid, pid)].append((tx_date, price))
    return lines


def pick_price(lines: List[Tuple], end_dt) -> Decimal:
    """Chọn giá giống `latest_purchase_price`: gần nhất tới end_dt, không có thì gần nhất bất kỳ."""
    if not lines:
        return ZERO
    for tx_date, price in lines:
        if tx_date <= end_dt:
            return _dec(price)
    return _dec(lines[0][1])
