import logging
from collections import defaultdict
from decimal import Decimal
from typing import Callable, Optional, Dict, Any, List, Set, Tuple
from datetime import datetime
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.models.transaction_model import Transaction
from app.models.transactionDetail_model import TransactionDetail
from app.models.product_model import Product
from app.models.intent_model import Intent
from app.models.inventory_model import InventoryTransaction
from app.models.bom_model import BillOfMaterial
from app.models.supplier_model import Supplier
from app.services.period_service import PeriodService
from app.services.reports.report_base import ReportBase
from app.services.reports.fifo_cost import compute_fifo, fifo_sale_costs, latest_purchase_price, load_fifo_rows

logger = logging.getLogger(__name__)


def sale_tx_qty(sale_rows: List) -> Dict[tuple, Decimal]:
    """Tổng SL bán của mỗi (giao dịch, sản phẩm) — chia giá vốn khi 1 giao dịch có nhiều dòng cùng sản phẩm."""
    tx_qty: Dict[tuple, Decimal] = {}
    for r in sale_rows:
        key = (r.transaction_id, r.product_id)
        tx_qty[key] = tx_qty.get(key, Decimal("0")) + Decimal(str(r.quantity or 0))
    return tx_qty


def allocate_line_cogs(
    sale_rows: List,
    fifo: Dict,
    price_of: Callable[[int], Decimal],
    material_cost: Optional[Dict[Tuple[int, int], Decimal]] = None,
) -> List[Optional[Decimal]]:
    """Giá vốn của từng dòng bán theo đúng thứ tự `sale_rows` (None = dòng không gắn sản phẩm)."""
    material_cost = material_cost or {}
    tx_qty = sale_tx_qty(sale_rows)
    costs: List[Optional[Decimal]] = []
    for r in sale_rows:
        if not r.product_id:
            costs.append(None)
            continue
        key = (r.transaction_id, r.product_id)
        total_qty = tx_qty[key]
        qty = Decimal(str(r.quantity or 0))
        share = qty / total_qty if total_qty > 0 else Decimal("0")
        fifo_qty, fifo_cost = fifo.get(key, (Decimal("0"), Decimal("0")))
        line_cogs = fifo_cost * share
        bom_cost = material_cost.get(key)
        if bom_cost is not None:
            # Phần làm từ nguyên liệu theo định mức
            line_cogs += bom_cost * share
        # Phần bán không qua sổ kho (vd: thành phẩm bán khi tồn = 0) -> giá nhập gần nhất
        uncovered = max(total_qty - fifo_qty, Decimal("0")) * share
        if uncovered > 0 and bom_cost is None:
            line_cogs += uncovered * price_of(r.product_id)
        costs.append(line_cogs)
    return costs


class BomInputs:
    """Dữ liệu một cửa hàng cần để tính giá vốn nguyên liệu của món có định mức (xem `load_bom_inputs`)."""

    __slots__ = ("materials_by_tx", "mat_fifo", "bom_need")

    def __init__(self):
        self.materials_by_tx: Dict[int, Set[int]] = defaultdict(set)
        self.mat_fifo: Dict[Tuple[int, int], Tuple[Decimal, Decimal]] = {}
        self.bom_need: Dict[Tuple[int, int], Decimal] = {}


def load_bom_inputs(db: Session, rows_by_user: Dict[int, List]) -> Dict[int, "BomInputs"]:
    """
    Nạp dữ liệu giá vốn nguyên liệu của nhiều cửa hàng bằng số truy vấn cố định.
    rows_by_user: {user_id: các dòng bán trong kỳ}. Cửa hàng không có xuất nguyên liệu kèm giao dịch bán thì không có mặt trong kết quả.
    """
    sale_tx_by_user: Dict[int, Set[int]] = {}
    sold_by_user: Dict[int, Dict[int, Set[int]]] = {}
    for uid, rows in rows_by_user.items():
        sold_by_tx: Dict[int, Set[int]] = defaultdict(set)
        for r in rows:
            if r.product_id:
                sold_by_tx[r.transaction_id].add(r.product_id)
        if sold_by_tx:
            sold_by_user[uid] = sold_by_tx
            sale_tx_by_user[uid] = set(sold_by_tx)
    if not sale_tx_by_user:
        return {}

    all_tx_ids = {t for ids in sale_tx_by_user.values() for t in ids}
    out_rows = (
        db.query(InventoryTransaction.user_id, InventoryTransaction.transaction_id, InventoryTransaction.product_id)
        .filter(
            InventoryTransaction.user_id.in_(list(sale_tx_by_user)),
            InventoryTransaction.inventory_type == "OUT",
            InventoryTransaction.transaction_id.in_(all_tx_ids),
        )
        .distinct()
        .all()
    )
    result: Dict[int, BomInputs] = {}
    for uid, tx_id, pid in out_rows:
        if tx_id not in sale_tx_by_user.get(uid, ()):
            continue
        if pid not in sold_by_user[uid][tx_id]:
            result.setdefault(uid, BomInputs()).materials_by_tx[tx_id].add(pid)
    if not result:
        return {}

    material_ids_by_user = {
        uid: {pid for mids in inp.materials_by_tx.values() for pid in mids} for uid, inp in result.items()
    }
    fifo_rows = load_fifo_rows(
        db, list(result), {pid for ids in material_ids_by_user.values() for pid in ids}
    )
    finished_ids_by_user = {
        uid: {pid for tx_id in inp.materials_by_tx for pid in sold_by_user[uid][tx_id]}
        for uid, inp in result.items()
    }
    for uid, inp in result.items():
        inp.mat_fifo = compute_fifo(fifo_rows[uid], material_ids_by_user[uid])

    for line in (
        db.query(BillOfMaterial)
        .filter(
            BillOfMaterial.user_id.in_(list(result)),
            BillOfMaterial.finished_product_id.in_({p for ids in finished_ids_by_user.values() for p in ids}),
            BillOfMaterial.material_product_id.in_({p for ids in material_ids_by_user.values() for p in ids}),
        )
        .all()
    ):
        uid = line.user_id
        if (
            uid in result
            and line.finished_product_id in finished_ids_by_user[uid]
            and line.material_product_id in material_ids_by_user[uid]
        ):
            result[uid].bom_need[(line.finished_product_id, line.material_product_id)] = Decimal(
                str(line.quantity_per_unit or 0)
            )
    return result


def compute_bom_costs(
    sale_rows,
    tx_qty: Dict[tuple, Decimal],
    own_fifo: Dict[Tuple[int, int], Tuple[Decimal, Decimal]],
    inputs: Optional[BomInputs],
) -> Dict[Tuple[int, int], Decimal]:
    """
    {(transaction_id bán, product_id thành phẩm): giá vốn nguyên liệu đã xuất cho phần thành phẩm đó}.

    Nguyên liệu xuất kho gắn với giao dịch bán (OUT, transaction_id = giao dịch bán) mà không phải chính
    mặt hàng được bán. Một giao dịch có nhiều món dùng chung nguyên liệu (vd phở + bún cùng thịt bò):
    chia giá vốn nguyên liệu theo lượng cần theo định mức hiện tại x số phần làm từ nguyên liệu;
    không có định mức để đối chiếu thì chia đều theo số phần.
    """
    if inputs is None or not inputs.materials_by_tx:
        return {}
    sold_by_tx: Dict[int, Set[int]] = defaultdict(set)
    for r in sale_rows:
        if r.product_id:
            sold_by_tx[r.transaction_id].add(r.product_id)

    zero = Decimal("0")
    result: Dict[Tuple[int, int], Decimal] = {}
    for tx_id, mids in inputs.materials_by_tx.items():
        # Số phần mỗi món làm từ nguyên liệu = SL bán - phần lấy từ tồn thành phẩm có sẵn
        made: Dict[int, Decimal] = {}
        for pid in sold_by_tx[tx_id]:
            own_qty = own_fifo.get((tx_id, pid), (zero, zero))[0]
            made[pid] = max(tx_qty.get((tx_id, pid), zero) - own_qty, zero)
        for mid in mids:
            cost = inputs.mat_fifo.get((tx_id, mid), (zero, zero))[1]
            if cost <= 0:
                continue
            weights = {pid: inputs.bom_need.get((pid, mid), zero) * q for pid, q in made.items()}
            if sum(weights.values()) <= 0:
                weights = {pid: q for pid, q in made.items() if q > 0} or {pid: Decimal("1") for pid in made}
            total_w = sum(weights.values())
            for pid, w in weights.items():
                if w > 0:
                    result[(tx_id, pid)] = result.get((tx_id, pid), zero) + cost * w / total_w
    return result


class SalesPurchaseReportMixin(ReportBase):
    @classmethod
    def get_product_sales_breakdown(
        cls,
        db: Session,
        user_id: int,
        start_dt: datetime,
        end_dt: datetime,
        business_type: Optional[str] = None,
        tx_cogs_out: Optional[Dict[int, Decimal]] = None
    ) -> List[Dict[str, Any]]:
        """tx_cogs_out: nếu truyền dict, hàm điền giá vốn của từng giao dịch bán (transaction_id -> cogs)."""
        bt = (business_type or cls._get_user_business_type(db, user_id)).upper()

        # Từng dòng bán trong kỳ (giữ transaction_id để gắn giá vốn FIFO của đúng lần xuất kho)
        sale_rows = db.query(
            TransactionDetail.transaction_id,
            TransactionDetail.product_id,
            func.coalesce(TransactionDetail.product_name, Product.product_name).label("product_name"),
            TransactionDetail.unit,
            TransactionDetail.quantity,
            TransactionDetail.subtotal,
        ).join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)\
         .join(Intent, Transaction.intent_id == Intent.intent_id)\
         .outerjoin(Product, TransactionDetail.product_id == Product.product_id)\
         .filter(
             Transaction.user_id == user_id,
             Intent.intent_name == "ban_hang",
             Transaction.transaction_date >= start_dt,
             Transaction.transaction_date <= end_dt
         ).all()

        # Mọi mô hình đều tính giá vốn: SERVICE có bán hàng hóa đã nhập thì vẫn phải trừ giá nhập
        # (dịch vụ thuần không có lịch sử nhập -> giá vốn tự bằng 0)
        fifo = fifo_sale_costs(
            db, user_id, (r.product_id for r in sale_rows), untracked_sales=(bt == "SERVICE")
        )

        # Món có định mức (BOM): lúc bán kho xuất NGUYÊN LIỆU gắn với giao dịch bán, không xuất thành phẩm.
        # Giá vốn của món = giá vốn FIFO của các phiếu xuất nguyên liệu đó.
        material_cost = cls._bom_material_costs(db, user_id, sale_rows, sale_tx_qty(sale_rows), fifo)

        fallback_price: Dict[int, Decimal] = {}

        def price_of(product_id: int) -> Decimal:
            if product_id not in fallback_price:
                fallback_price[product_id] = latest_purchase_price(db, user_id, product_id, end_dt)
            return fallback_price[product_id]

        groups: Dict[tuple, Dict[str, Any]] = {}
        for r, line_cogs in zip(sale_rows, allocate_line_cogs(sale_rows, fifo, price_of, material_cost)):
            g = groups.setdefault((r.product_id, r.product_name, r.unit), {
                "qty": Decimal("0"), "revenue": Decimal("0"), "cogs": Decimal("0"),
            })
            g["qty"] += Decimal(str(r.quantity or 0))
            g["revenue"] += Decimal(str(r.subtotal or 0))
            if line_cogs is None:
                continue
            g["cogs"] += line_cogs
            if tx_cogs_out is not None:
                tx_cogs_out[r.transaction_id] = tx_cogs_out.get(r.transaction_id, Decimal("0")) + line_cogs

        results = []
        for (prod_id, prod_name, unit), g in groups.items():
            sold_qty_dec = g["qty"]
            rev_dec = g["revenue"]
            prod_cogs = g["cogs"].quantize(Decimal("0.01"))
            # Giá vốn bình quân / đơn vị của lượng đã bán (FIFO)
            cost_price = (prod_cogs / sold_qty_dec).quantize(Decimal("0.01")) if sold_qty_dec > 0 else Decimal("0.00")
            gross_profit = rev_dec - prod_cogs

            results.append({
                "product_id": prod_id,
                "product_name": prod_name or (f"Sản phẩm #{prod_id}" if prod_id else "Mặt hàng khác"),
                "quantity_sold": sold_qty_dec,
                "unit": unit or "",
                "revenue": rev_dec,
                "cost_price": cost_price,
                "cogs": prod_cogs,
                "gross_profit": gross_profit
            })

        return results

    @staticmethod
    def _bom_material_costs(
        db: Session,
        user_id: int,
        sale_rows,
        tx_qty: Dict[tuple, Decimal],
        own_fifo: Dict[Tuple[int, int], Tuple[Decimal, Decimal]],
    ) -> Dict[Tuple[int, int], Decimal]:
        """Giá vốn nguyên liệu của món có định mức, một cửa hàng (cách tính: `compute_bom_costs`)."""
        inputs = load_bom_inputs(db, {user_id: sale_rows}).get(user_id)
        return compute_bom_costs(sale_rows, tx_qty, own_fifo, inputs)

    @classmethod
    def calculate_cogs(
        cls,
        db: Session,
        user_id: int,
        start_dt: datetime,
        end_dt: datetime,
        business_type: Optional[str] = None
    ) -> Decimal:
        bt = (business_type or cls._get_user_business_type(db, user_id)).upper()

        product_breakdown = cls.get_product_sales_breakdown(db, user_id, start_dt, end_dt, bt)
        total_prod_cogs = sum(item["cogs"] for item in product_breakdown)

        # Giá vốn chỉ phát sinh khi có bán hàng: chưa bán thì tiền nhập hàng là hàng tồn kho, không phải giá vốn
        if not product_breakdown:
            return Decimal("0.00")

        if bt == "PRODUCER":
            if total_prod_cogs > 0:
                return total_prod_cogs
            purchase_result = db.query(
                func.coalesce(func.sum(Transaction.total_amount), 0).label("total_purchase")
            ).join(Intent, Transaction.intent_id == Intent.intent_id)\
             .filter(
                 Transaction.user_id == user_id,
                 Intent.intent_name.in_(["mua_hang", "nhap_hang"]),
                 Transaction.transaction_date >= start_dt,
                 Transaction.transaction_date <= end_dt
             ).first()
            return Decimal(str(purchase_result.total_purchase or 0)) if purchase_result else Decimal("0.00")

        return Decimal(str(total_prod_cogs))

    @classmethod
    def get_sales_report(
        cls,
        db: Session,
        user_id: int,
        period_params: Dict[str, Any]
    ) -> Dict[str, Any]:
        period = PeriodService.resolve_period(**period_params)
        closed_status = cls._check_period_closed(db, user_id, period)

        start_dt = period["start_datetime"]
        end_dt = period["end_datetime"]

        tx_query = db.query(
            func.count(Transaction.transaction_id).label("tx_count"),
            func.coalesce(func.sum(Transaction.total_amount), 0).label("total_sales")
        ).join(Intent, Transaction.intent_id == Intent.intent_id)\
         .filter(
             Transaction.user_id == user_id,
             Intent.intent_name == "ban_hang",
             Transaction.transaction_date >= start_dt,
             Transaction.transaction_date <= end_dt
         ).first()

        tx_count = tx_query.tx_count if tx_query else 0
        total_sales = Decimal(str(tx_query.total_sales or 0))
        avg_order = (total_sales / tx_count) if tx_count > 0 else Decimal("0.00")

        status_query = db.query(
            Transaction.payment_status,
            func.coalesce(func.sum(Transaction.total_amount), 0).label("amount")
        ).join(Intent, Transaction.intent_id == Intent.intent_id)\
         .filter(
             Transaction.user_id == user_id,
             Intent.intent_name == "ban_hang",
             Transaction.transaction_date >= start_dt,
             Transaction.transaction_date <= end_dt
         ).group_by(Transaction.payment_status).all()

        payment_status_dict = {
            "PAID": Decimal("0.00"),
            "PARTIAL": Decimal("0.00"),
            "PENDING": Decimal("0.00")
        }
        for st, amt in status_query:
            if st in payment_status_dict:
                payment_status_dict[st] = Decimal(str(amt or 0))

        business_type = cls._get_user_business_type(db, user_id)
        products_breakdown = cls.get_product_sales_breakdown(db, user_id, start_dt, end_dt, business_type)
        cogs = sum(item["cogs"] for item in products_breakdown)
        gross_profit = total_sales - cogs

        return {
            "period": {
                "type": period["period_type"],
                "start": period["period_start"].isoformat(),
                "end": period["period_end"].isoformat(),
                "is_closed": closed_status["is_closed"],
                "closing_id": closed_status["closing_id"]
            },
            "total_sales": total_sales,
            "cogs": cogs,
            "gross_profit": gross_profit,
            "transaction_count": tx_count,
            "average_order_value": round(avg_order, 2),
            "payment_status": payment_status_dict,
            "products": products_breakdown
        }

    @classmethod
    def get_purchase_report(
        cls,
        db: Session,
        user_id: int,
        period_params: Dict[str, Any]
    ) -> Dict[str, Any]:
        period = PeriodService.resolve_period(**period_params)
        closed_status = cls._check_period_closed(db, user_id, period)

        start_dt = period["start_datetime"]
        end_dt = period["end_datetime"]

        tx_query = db.query(
            func.count(Transaction.transaction_id).label("tx_count"),
            func.coalesce(func.sum(Transaction.total_amount), 0).label("total_purchase")
        ).join(Intent, Transaction.intent_id == Intent.intent_id)\
         .filter(
             Transaction.user_id == user_id,
             Intent.intent_name == "mua_hang",
             Transaction.transaction_date >= start_dt,
             Transaction.transaction_date <= end_dt
         ).first()

        tx_count = tx_query.tx_count if tx_query else 0
        total_purchase = Decimal(str(tx_query.total_purchase or 0))

        supplier_query = db.query(
            Transaction.supplier_id,
            Supplier.supplier_name,
            func.count(Transaction.transaction_id).label("supplier_tx_count"),
            func.coalesce(func.sum(Transaction.total_amount), 0).label("supplier_amount")
        ).join(Intent, Transaction.intent_id == Intent.intent_id)\
         .outerjoin(Supplier, Transaction.supplier_id == Supplier.supplier_id)\
         .filter(
             Transaction.user_id == user_id,
             Intent.intent_name == "mua_hang",
             Transaction.transaction_date >= start_dt,
             Transaction.transaction_date <= end_dt
         ).group_by(Transaction.supplier_id, Supplier.supplier_name).all()

        suppliers = []
        for s_id, s_name, s_count, s_amt in supplier_query:
            suppliers.append({
                "supplier_id": s_id,
                "supplier_name": s_name or "Nhà cung cấp vãng lai",
                "total_amount": Decimal(str(s_amt or 0)),
                "transaction_count": s_count
            })

        return {
            "period": {
                "type": period["period_type"],
                "start": period["period_start"].isoformat(),
                "end": period["period_end"].isoformat(),
                "is_closed": closed_status["is_closed"],
                "closing_id": closed_status["closing_id"]
            },
            "total_purchase": total_purchase,
            "transaction_count": tx_count,
            "suppliers": suppliers
        }
