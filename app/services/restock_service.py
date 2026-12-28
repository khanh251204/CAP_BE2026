"""
Gợi ý nhập hàng (READ-ONLY): lượng bán trung bình mỗi ngày so với tồn kho.

- Lượng dùng mỗi ngày = tổng xuất kho (bán, xuất dùng) trong WINDOW_DAYS ngày gần nhất / số ngày có theo dõi.
  Hàng hỏng và kiểm kê không tính là nhu cầu. Hàng đã hết thì chỉ chia tới ngày xuất cuối, vì hết hàng nên không bán được.
- Món tự làm không cần nhập: quy ra nguyên liệu. Đơn bán lúc món chưa khai định mức (kho không trừ) tính theo định mức hiện tại.
- Nên nhập = lượng dùng mỗi ngày x số ngày muốn đủ bán + mức tối thiểu - tồn kho, làm tròn lên (theo thùng / gói nếu có khai).
- Mới theo dõi chưa đủ MIN_HISTORY_DAYS ngày hoặc bán chưa đủ MIN_SELL_DAYS ngày thì nói "chưa đủ số liệu", không đoán.
"""
import math
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.intent_model import Intent
from app.models.inventory_model import InventoryTransaction
from app.models.product_model import Product
from app.models.transaction_model import Transaction
from app.models.transactionDetail_model import TransactionDetail
from app.repositories.product_repository import get_last_import_prices
from app.services.bom_service import BomService
from app.services.product_unit_service import units_by_product
from app.services.sales_policy import get_user_business_type, normalize_product_type, unit_key, unit_ratio
from app.services.stock_status import _fmt

WINDOW_DAYS = 30
MIN_HISTORY_DAYS = 7
MIN_SELL_DAYS = 3
SOON_DAYS = 2
DEFAULT_COVER_DAYS = 7
MAX_COVER_DAYS = 30
SPOKEN_ITEMS = 5
SALE_INTENTS = ("ban_hang", "ghi_no_khach_hang", "ghi_no_phai_thu")
_SMALL_UNITS = {"g", "gr", "gam", "gram", "ml"}
_LARGE_UNITS = {"kg", "ky", "ki", "kilogram", "l", "lit", "m", "met", "lang"}


def cover_days_from_text(text: Optional[str]) -> int:
    """'cần nhập gì cho 3 ngày tới' -> 3, '2 tuần' -> 14. Không nói thì mặc định."""
    found = re.search(r"(\d+)\s*(ngày|tuần)", str(text or "").lower())
    if not found:
        return DEFAULT_COVER_DAYS
    days = int(found.group(1)) * (7 if found.group(2) == "tuần" else 1)
    return min(max(days, 1), MAX_COVER_DAYS)


def _ceil_step(value: float, step: float) -> float:
    return round(math.ceil(round(value / step, 6)) * step, 2)


def round_up(need: float, unit: Optional[str]) -> float:
    """Làm tròn lên số dễ mua: 1.234 g -> 1.300 g, 2,34 kg -> 2,4 kg, 12,1 lon -> 13 lon."""
    key = unit_key(unit)
    if key in _SMALL_UNITS:
        return _ceil_step(need, 100 if need >= 1000 else 10)
    if key in _LARGE_UNITS and need < 10:
        return _ceil_step(need, 0.1)
    return _ceil_step(need, 1)


def order_quantity(need: float, unit: Optional[str], packs: List[Dict[str, Any]]) -> Tuple[float, str, float]:
    """(số lượng, đơn vị mua, số lượng theo đơn vị kho). Cần từ nửa thùng trở lên thì mua chẵn thùng."""
    usable = [p for p in packs if float(p["factor"]) > 1 and need >= float(p["factor"]) / 2]
    if usable:
        pack = max(usable, key=lambda p: float(p["factor"]))
        count = _ceil_step(need / float(pack["factor"]), 1)
        return count, pack["unit_name"], round(count * float(pack["factor"]), 2)
    quantity = round_up(need, unit)
    return quantity, unit or "", quantity


class RestockService:
    @classmethod
    def suggest(cls, db: Session, user_id: int, cover_days: int = DEFAULT_COVER_DAYS,
                today: Optional[date] = None) -> Dict[str, Any]:
        cover_days = min(max(int(cover_days or DEFAULT_COVER_DAYS), 1), MAX_COVER_DAYS)
        base = {"success": True, "status": "success", "cover_days": cover_days, "window_days": WINDOW_DAYS,
                "items": [], "not_enough_data": [], "dishes_without_bom": [], "supported": True}
        if get_user_business_type(db, user_id) == "SERVICE":
            return {**base, "supported": False, "message": "Cửa hàng dịch vụ không theo dõi kho nên không có gợi ý nhập hàng."}

        today = today or datetime.now().date()
        start = datetime.combine(today - timedelta(days=WINDOW_DAYS - 1), time.min)
        products = db.query(Product).filter(Product.user_id == user_id, Product.is_active.is_(True)).all()
        buyable = {p.product_id: p for p in products if normalize_product_type(p.product_type) != "FINISHED_GOOD"}
        dishes = {p.product_id: p for p in products if p.product_id not in buyable}

        used, base["dishes_without_bom"] = cls._usage(db, user_id, start, dishes)
        first_seen, stock = cls._stock(db, user_id)
        units = units_by_product(db, user_id, buyable)
        prices = get_last_import_prices(db, user_id)

        for pid, p in buyable.items():
            by_day = {d: q for d, q in used.get(pid, {}).items() if q > 0 and d <= today}
            left = stock.get(pid, 0.0)
            minimum = float(p.min_quantity or 0)
            seen = min([d for d in (first_seen.get(pid), min(by_day, default=None)) if d], default=None)
            row = {"product_id": pid, "product_name": p.product_name, "unit": p.default_unit or "", "stock": left}
            if not by_day:
                # Lâu nay không bán thì hết cũng không cần nhập; hàng mới thì cho biết là chưa đủ số liệu
                if left <= minimum and (seen is None or seen >= start.date()):
                    base["not_enough_data"].append(row)
                continue
            if len(by_day) < MIN_SELL_DAYS or (today - seen).days + 1 < MIN_HISTORY_DAYS:
                if left <= minimum:
                    base["not_enough_data"].append(row)
                continue
            end = max(by_day) if left <= 0 else today
            days = (end - max(seen, start.date())).days + 1
            per_day = sum(by_day.values()) / days
            need = per_day * cover_days + minimum - max(left, 0)
            if need <= 1e-6:
                continue
            quantity, unit, stock_quantity = order_quantity(need, p.default_unit, units.get(pid, []))
            days_left = max(left, 0) / per_day
            base["items"].append({
                **row, "per_day": round(per_day, 2), "days_left": round(days_left, 1), "min_quantity": minimum,
                "status": "out" if left <= 0 else "soon" if days_left <= SOON_DAYS else "plan",
                "suggest_quantity": quantity, "suggest_unit": unit, "suggest_stock_quantity": stock_quantity,
                # Tên trường này được CostGuardRoute che với nhân viên không được xem giá vốn
                "last_import_price": prices.get(pid),
            })
        base["items"].sort(key=lambda i: (i["days_left"], i["product_name"]))
        base["not_enough_data"].sort(key=lambda i: i["product_name"])
        return {**base, "message": cls._message(base)}

    # ------------------------------------------------------------------
    @staticmethod
    def _stock(db: Session, user_id: int) -> Tuple[Dict[int, date], Dict[int, float]]:
        """Ngày đầu có sổ kho và tồn hiện tại (dòng sổ kho mới nhất) của từng mặt hàng."""
        inv = InventoryTransaction
        rows = (
            db.query(inv.product_id, func.min(inv.created_at), func.max(inv.inventory_transaction_id))
            .filter(inv.user_id == user_id).group_by(inv.product_id).all()
        )
        first = {pid: at.date() for pid, at, _ in rows if at}
        last_ids = [last for _, _, last in rows]
        if not last_ids:
            return first, {}
        latest = db.query(inv.product_id, inv.quantity_after).filter(inv.inventory_transaction_id.in_(last_ids)).all()
        return first, {pid: float(q or 0) for pid, q in latest}

    @classmethod
    def _usage(cls, db: Session, user_id: int, start: datetime, dishes: Dict[int, Product]):
        """({product_id: {ngày: lượng dùng}}, tên các món đã bán mà chưa khai định mức)."""
        inv, used = InventoryTransaction, defaultdict(lambda: defaultdict(float))
        # Đơn ghi lùi ngày: tính theo ngày giao dịch, không theo lúc bấm lưu
        moved_at = func.coalesce(Transaction.transaction_date, inv.created_at)
        out_by_sale: Dict[Tuple[int, int], float] = defaultdict(float)
        for pid, tx_id, quantity, at in (
            db.query(inv.product_id, inv.transaction_id, inv.quantity, moved_at)
            .outerjoin(Transaction, Transaction.transaction_id == inv.transaction_id)
            .filter(inv.user_id == user_id, inv.inventory_type == "OUT", moved_at >= start).all()
        ):
            used[pid][at.date()] += float(quantity or 0)
            if tx_id:
                out_by_sale[(tx_id, pid)] += float(quantity or 0)

        if not dishes:
            return used, []
        sold: Dict[Tuple[int, int], float] = defaultdict(float)
        sold_on: Dict[int, date] = {}
        dish_units = units_by_product(db, user_id, dishes)
        for tx_id, pid, quantity, unit, at in (
            db.query(TransactionDetail.transaction_id, TransactionDetail.product_id, TransactionDetail.quantity,
                     TransactionDetail.unit, Transaction.transaction_date)
            .join(Transaction, Transaction.transaction_id == TransactionDetail.transaction_id)
            .join(Intent, Intent.intent_id == Transaction.intent_id)
            .filter(Transaction.user_id == user_id, Intent.intent_name.in_(SALE_INTENTS),
                    Transaction.transaction_date >= start, TransactionDetail.product_id.in_(list(dishes))).all()
        ):
            ratio = unit_ratio(unit, dishes[pid].default_unit, dish_units.get(pid)) or 1
            sold[(tx_id, pid)] += float(quantity or 0) * float(ratio)
            sold_on[tx_id] = at.date()

        recipes = BomService(db).get_lines_by_finished(user_id, dishes)
        missing = set()
        for (tx_id, pid), quantity in sold.items():
            made = quantity - out_by_sale.get((tx_id, pid), 0)  # phần bán từ món làm sẵn không tốn thêm nguyên liệu
            if made <= 0:
                continue
            recipe = recipes.get(pid)
            if not recipe:
                missing.add(dishes[pid].product_name)
            elif not any((tx_id, line["material_product_id"]) in out_by_sale for line in recipe):
                for line in recipe:
                    used[line["material_product_id"]][sold_on[tx_id]] += made * line["quantity_per_unit"]
        return used, sorted(missing)

    @staticmethod
    def _message(data: Dict[str, Any]) -> str:
        items, days = data["items"], data["cover_days"]
        if not items:
            if data["not_enough_data"]:
                return "Chưa đủ số liệu bán hàng để gợi ý. Bán thêm ít nhất một tuần rồi xem lại."
            return f"Hàng trong kho đủ bán {days} ngày tới, chưa cần nhập thêm."
        listed = ", ".join(
            f"{i['product_name']} {_fmt(i['suggest_quantity'])} {i['suggest_unit']}".strip() for i in items[:SPOKEN_ITEMS]
        )
        more = len(items) - SPOKEN_ITEMS
        return f"Để đủ bán {days} ngày tới, nên nhập {len(items)} mặt hàng: {listed}" + (f" và {more} món khác." if more > 0 else ".")
