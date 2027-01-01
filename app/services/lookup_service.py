"""
Trả lời câu hỏi số liệu của intent tra_cuu (READ-ONLY).

- Doanh thu / chi phí / lợi nhuận lấy từ ReportService.get_summary_report nên luôn khớp màn Báo cáo.
- Công nợ tính trên Debt có status != PAID, cùng quy tắc với báo cáo.
- Mọi truy vấn lọc theo user_id.
"""
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.customer_model import Customer
from app.models.debt_model import Debt
from app.models.intent_model import Intent
from app.models.inventory_model import InventoryTransaction
from app.models.supplier_model import Supplier
from app.models.transaction_model import Transaction
from app.models.transactionDetail_model import TransactionDetail
from app.services.party_match_service import (
    CUSTOMER,
    SUPPLIER,
    describe_option,
    match_qualified,
    party_id,
    party_name,
)
from app.services.duplicate_guard import normalize_name
from app.services.period_service import PeriodService
from app.services.report_service import ReportService
from app.services.stock_status import _fmt

TOP_LIMIT = 5
COLLECT_DEBT_INTENTS = ("thu_no_khach_hang", "thu_no_phai_thu", "thu_no_khach")
PURCHASE_INTENTS = ("mua_hang", "nhap_hang")
# Giao dịch làm hàng vào kho; còn lại (khách trả hàng, sửa đơn bán) không tính là nhập
STOCK_IN_INTENTS = PURCHASE_INTENTS + ("nhap_kho", "ghi_no_phai_tra", "ghi_no_nha_cung_cap")
PERIOD_LOAI = ("loi_lo", "doanh_thu", "chi_phi", "nhap_hang", "ban_chay", "thu_no")

# Cách xưng hô / loại hình đứng trước tên, không phải lúc nào cũng có trong danh bạ
_TITLES = re.compile(
    r"^(?:(?:anh|chị|em|cô|chú|bác|dì|cậu|mợ|thím|dượng|ông|bà|bé|thầy|khách|khách hàng|"
    r"đại lý|công ty|cty|nhà cung cấp|ncc|cửa hàng|tiệm|xưởng|lò|vựa)\s+)+",
    re.IGNORECASE,
)


def _money(value: Any) -> str:
    amount = float(value or 0)
    return f"-{_fmt(abs(amount))}đ" if amount < 0 else f"{_fmt(amount)}đ"


def _ok(message: str, **data: Any) -> Dict[str, Any]:
    return {"status": "success", "success": True, "message": message, **data}


def _core(name: str) -> str:
    """'Chị Lan' -> 'lan'. Tên chỉ có mỗi từ xưng hô thì giữ nguyên."""
    clean = re.sub(r"\s+", " ", str(name or "")).strip()
    return normalize_name(_TITLES.sub("", clean) or clean)


def match_names(rows: List[Tuple[int, str]], query: str) -> List[Tuple[int, str]]:
    """
    Tìm người theo tên nói, từ chặt đến lỏng; dừng ở mức đầu tiên có kết quả:
    1. Trùng nguyên tên ("chị Lan"). 2. Trùng khi bỏ xưng hô ("Lan"). 3. Tên có chứa đủ các chữ ("Lan chợ Bình Tây").
    Nhiều người cùng mức thì trả hết để người dùng tự chọn, không lấy đại người đầu tiên.
    """
    full, core = normalize_name(query), _core(query)
    if not full:
        return []
    exact = [r for r in rows if normalize_name(r[1]) == full]
    if exact:
        return exact
    same_core = [r for r in rows if _core(r[1]) == core]
    if same_core:
        return same_core
    return [r for r in rows if f" {core} " in f" {normalize_name(r[1])} "]


class LookupService:

    @classmethod
    def lookup(cls, db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        result = cls._answer(db, user_id, payload)
        # App hiện kỳ trên thẻ trả lời; tồn kho và công nợ hỏi không kèm thời gian là số hiện tại nên không có kỳ
        if payload.get("loai") in PERIOD_LOAI or cls._debt_period(payload):
            result["period_label"] = payload.get("period_label")
            period = PeriodService.resolve_period(**(payload.get("period_params") or {}))
            result["period"] = {
                "type": period["period_type"],
                "start": period["period_start"].isoformat(),
                "end": period["period_end"].isoformat(),
            }
        return result

    @staticmethod
    def _debt_period(payload: Dict[str, Any]) -> bool:
        """Hỏi danh sách người nợ có kèm mốc thời gian ("hôm nay có bao nhiêu người nợ")."""
        loai = payload.get("loai")
        ranking = loai == "xep_hang_no" or (loai == "no_ncc" and not payload.get("supplier"))
        return ranking and bool(payload.get("period_said"))

    @classmethod
    def _answer(cls, db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        loai = payload.get("loai")
        if loai in ("loi_lo", "doanh_thu", "chi_phi", "nhap_hang"):
            return cls._report(db, user_id, loai, payload)
        if loai == "ban_chay":
            return cls._best_sellers(db, user_id, payload)
        if loai == "thu_no":
            return cls._debt_collected(db, user_id, payload)
        if loai == "xep_hang_no":
            return cls._debt_ranking(db, user_id, "RECEIVABLE", payload)
        if loai == "no_mot_nguoi":
            return cls._debt_of_person(db, user_id, payload.get("customer") or payload.get("supplier"), "RECEIVABLE")
        if loai == "no_ncc":
            if payload.get("supplier"):
                return cls._debt_of_person(db, user_id, payload["supplier"], "PAYABLE")
            return cls._debt_ranking(db, user_id, "PAYABLE", payload)
        if loai == "ton_kho":
            if payload.get("stock_view") == "in_stock":
                return cls._in_stock(db, user_id)
            return cls._low_stock(db, user_id)
        if loai == "goi_y_nhap":
            return cls._restock(db, user_id, payload)
        raise ValueError(f"loai tra cứu không hỗ trợ: {loai}")

    # ------------------------------------------------------------------ Báo cáo
    @classmethod
    def _report(cls, db: Session, user_id: int, loai: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        params = payload.get("period_params") or {}
        label = payload.get("period_label") or "Hôm nay"
        report = ReportService.get_summary_report(db=db, user_id=user_id, period_params=params)
        revenue, expense = report["revenue"]["total"], report["expense"]["total"]
        purchase, profit = report["purchase"], report["profit"]["total"]

        if loai == "doanh_thu":
            message = f"{label}: doanh thu {_money(revenue)}."
            unpaid = cls._unpaid_sales(db, user_id, params)
            if unpaid > 0:
                message = f"{message[:-1]}, trong đó khách còn nợ {_money(unpaid)}."
            return _ok(message, report=report, unpaid_sales=float(unpaid))
        if loai == "chi_phi":
            return _ok(
                f"{label}: chi phí {_money(expense)}. Tiền nhập hàng {_money(purchase['total'])} tính riêng.",
                report=report,
            )
        if loai == "nhap_hang":
            items = cls._purchased_items(db, user_id, params)
            message = f"{label}: nhập hàng {_money(purchase['total'])}."
            if items:
                listed = ", ".join(cls._qty_text(i) for i in items[:TOP_LIMIT])
                more = len(items) - TOP_LIMIT
                message += f" Gồm {listed}" + (f" và {more} mặt hàng khác." if more > 0 else ".")
            return _ok(message, report=report, items=items)

        verdict = f"lời {_money(profit)}" if profit > 0 else f"lỗ {_money(abs(profit))}" if profit < 0 else "không lời không lỗ"
        return _ok(
            f"{label}: {verdict}. Doanh thu {_money(revenue)}, giá vốn {_money(report['profit']['cogs'])}, "
            f"chi phí {_money(expense)}.",
            report=report,
        )

    @staticmethod
    def _bounds(params: Dict[str, Any]):
        period = PeriodService.resolve_period(**params)
        return period["start_datetime"], period["end_datetime"]

    @classmethod
    def _unpaid_sales(cls, db: Session, user_id: int, params: Dict[str, Any]) -> Decimal:
        start, end = cls._bounds(params)
        total = (
            db.query(func.coalesce(func.sum(Debt.remaining_debt), 0))
            .join(Transaction, Debt.transaction_id == Transaction.transaction_id)
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(
                Debt.user_id == user_id,
                Transaction.user_id == user_id,
                Debt.direction == "RECEIVABLE",
                Debt.status != "PAID",
                Intent.intent_name == "ban_hang",
                Transaction.transaction_date >= start,
                Transaction.transaction_date <= end,
            )
            .scalar()
        )
        return Decimal(str(total or 0))

    @classmethod
    def _purchased_items(cls, db: Session, user_id: int, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        start, end = cls._bounds(params)
        amount = func.coalesce(func.sum(TransactionDetail.subtotal), 0)
        rows = (
            db.query(
                TransactionDetail.product_name,
                TransactionDetail.unit,
                func.coalesce(func.sum(TransactionDetail.quantity), 0),
                amount,
            )
            .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(
                Transaction.user_id == user_id,
                Intent.intent_name.in_(PURCHASE_INTENTS),
                Transaction.transaction_date >= start,
                Transaction.transaction_date <= end,
            )
            .group_by(TransactionDetail.product_id, TransactionDetail.product_name, TransactionDetail.unit)
            .order_by(amount.desc())
            .all()
        )
        return [
            {"product_name": n or "Mặt hàng khác", "unit": u or "", "quantity": float(q), "amount": float(a)}
            for n, u, q, a in rows
        ]

    @staticmethod
    def _qty_text(item: Dict[str, Any]) -> str:
        return " ".join(x for x in (_fmt(item["quantity"]), item["unit"], item["product_name"]) if x)

    @classmethod
    def _best_sellers(cls, db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        start, end = cls._bounds(payload.get("period_params") or {})
        label = payload.get("period_label") or "Tháng này"
        rows = ReportService.get_product_sales_breakdown(db, user_id, start, end)
        # Mỗi món một đơn vị khác nhau (lon, kg) nên xếp theo tiền bán được
        rows = sorted(rows, key=lambda r: r["revenue"], reverse=True)[:TOP_LIMIT]
        items = [
            {
                "product_name": r["product_name"], "unit": r["unit"],
                "quantity": float(r["quantity_sold"]), "amount": float(r["revenue"]),
            }
            for r in rows
        ]
        if not items:
            return _ok(f"{label}: chưa có giao dịch bán hàng nào.", items=[])
        listed = "; ".join(f"{i}. {cls._qty_text(x)} ({_money(x['amount'])})" for i, x in enumerate(items, 1))
        return _ok(f"{label}, bán nhiều nhất theo doanh thu: {listed}.", items=items)

    # ------------------------------------------------------------------ Công nợ
    @classmethod
    def _debt_collected(cls, db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        start, end = cls._bounds(payload.get("period_params") or {})
        total, count = (
            db.query(func.coalesce(func.sum(Transaction.total_amount), 0), func.count(Transaction.transaction_id))
            .join(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(
                Transaction.user_id == user_id,
                Intent.intent_name.in_(COLLECT_DEBT_INTENTS),
                Transaction.transaction_date >= start,
                Transaction.transaction_date <= end,
            )
            .one()
        )
        label = payload.get("period_label") or "Hôm nay"
        detail = f" ({count} lần thu)" if count else ""
        return _ok(f"{label}: thu nợ khách được {_money(total)}{detail}.", total=float(total), count=int(count))

    @staticmethod
    def _partner(direction: str):
        """(model, cột id, cột tên, cột id trên Debt)"""
        if direction == "PAYABLE":
            return Supplier, Supplier.supplier_id, Supplier.supplier_name, Debt.supplier_id
        return Customer, Customer.customer_id, Customer.customer_name, Debt.customer_id

    @classmethod
    def _open_debts(cls, db: Session, user_id: int, direction: str, ids: Optional[List[int]] = None,
                    between: Optional[Tuple[Any, Any]] = None):
        model, pk, name, fk = cls._partner(direction)
        remaining = func.coalesce(func.sum(Debt.remaining_debt), 0)
        query = (
            db.query(pk, name, remaining)
            .join(Debt, fk == pk)
            .filter(
                Debt.user_id == user_id, model.user_id == user_id,
                Debt.direction == direction, Debt.status != "PAID", Debt.remaining_debt > 0,
            )
        )
        if ids is not None:
            query = query.filter(pk.in_(ids))
        if between:
            # Ngày phát sinh khoản nợ là ngày giao dịch; nợ nhập tay không có giao dịch thì lấy ngày tạo
            day = func.coalesce(Transaction.transaction_date, Debt.created_at)
            query = query.outerjoin(Transaction, Debt.transaction_id == Transaction.transaction_id).filter(day.between(*between))
        return query.group_by(pk, name).order_by(remaining.desc(), pk).all()

    @classmethod
    def _debt_ranking(cls, db: Session, user_id: int, direction: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        within = cls._debt_period(payload)
        between = cls._bounds(payload.get("period_params") or {}) if within else None
        rows = cls._open_debts(db, user_id, direction, between=between)
        total = sum((Decimal(str(r[2])) for r in rows), Decimal("0"))
        people = [{"id": r[0], "name": r[1], "remaining": float(r[2])} for r in rows[:TOP_LIMIT]]
        payable = direction == "PAYABLE"
        data = {"direction": direction, "people": people, "total": float(total), "count": len(rows)}
        if within:
            return _ok(cls._new_debt_message(db, user_id, payable, payload, people, len(rows), total), **data)
        if not rows:
            return _ok("Bạn không nợ nhà cung cấp nào." if payable else "Không có khách nào đang nợ.", **data)
        listed = "; ".join(f"{i}. {p['name']} {_money(p['remaining'])}" for i, p in enumerate(people, 1))
        head = (
            f"Bạn đang nợ {len(rows)} nhà cung cấp, tổng {_money(total)}" if payable
            else f"Có {len(rows)} khách đang nợ, tổng {_money(total)}"
        )
        return _ok(f"{head}. Nhiều nhất: {listed}.", **data)

    @classmethod
    def _new_debt_message(cls, db: Session, user_id: int, payable: bool, payload: Dict[str, Any],
                          people: List[Dict[str, Any]], count: int, total: Decimal) -> str:
        """Người nợ mới trong kỳ (phần còn thiếu), kèm tổng đang nợ cả cũ lẫn mới."""
        label = payload.get("period_label") or "Hôm nay"
        kind = "nhà cung cấp" if payable else "khách"
        if count:
            listed = "; ".join(f"{i}. {p['name']} {_money(p['remaining'])}" for i, p in enumerate(people, 1))
            head = f"bạn nợ mới {count} {kind}" if payable else f"có {count} khách nợ mới"
            message = f"{label}: {head}, còn thiếu {_money(total)}. {listed}."
        else:
            message = f"{label}: " + ("bạn không nợ mới nhà cung cấp nào." if payable else "không có khách nào nợ mới.")
        every = cls._open_debts(db, user_id, "PAYABLE" if payable else "RECEIVABLE")
        if not every:
            return message
        owed = sum((Decimal(str(r[2])) for r in every), Decimal("0"))
        head = f"bạn đang nợ {len(every)} {kind}" if payable else f"{len(every)} khách đang nợ"
        return f"{message} Tính cả nợ cũ: {head}, tổng {_money(owed)}."

    @classmethod
    def _debt_of_person(cls, db: Session, user_id: int, name: str, direction: str) -> Dict[str, Any]:
        # Tên chỉ nói "anh Bảy" có thể nằm bên khách hoặc bên nhà cung cấp: bên này không có thì tìm bên kia
        other = "RECEIVABLE" if direction == "PAYABLE" else "PAYABLE"
        for side in (direction, other):
            model, pk, name_col, _ = cls._partner(side)
            matches = match_names(db.query(pk, name_col).filter(model.user_id == user_id).all(), name)
            if not matches:
                # "chị Lan bán bún": tên kèm mô tả hoặc số cuối điện thoại
                kind_key = SUPPLIER if side == "PAYABLE" else CUSTOMER
                matches = [(party_id(r), party_name(r)) for r in match_qualified(db, user_id, kind_key, name)]
            if matches:
                return cls._describe_people(db, user_id, name, side, matches)
        kind = "nhà cung cấp" if direction == "PAYABLE" else "khách hàng"
        return {
            "status": "supplier_not_found" if direction == "PAYABLE" else "customer_not_found",
            "success": False,
            "message": f"Không tìm thấy {kind} nào tên '{name}' trong danh bạ.",
        }

    @classmethod
    def _describe_people(cls, db: Session, user_id: int, name: str, direction: str, matches) -> Dict[str, Any]:
        owed = {r[0]: float(r[2]) for r in cls._open_debts(db, user_id, direction, [m[0] for m in matches])}
        model, pk, _, _ = cls._partner(direction)
        notes = dict(db.query(pk, model.note).filter(model.user_id == user_id, pk.in_([m[0] for m in matches])).all())
        people = sorted(
            (
                {"id": pid, "name": pname, "note": notes.get(pid) or None, "remaining": owed.get(pid, 0.0)}
                for pid, pname in matches
            ),
            key=lambda p: -p["remaining"],
        )
        payable = direction == "PAYABLE"
        data = {
            "view": "person", "direction": direction, "people": people,
            "total": sum(owed.values()), "count": len(people),
        }
        if len(people) == 1:
            p = people[0]
            if payable:
                text = f"Bạn đang nợ {p['name']} {_money(p['remaining'])}." if p["remaining"] else f"Bạn không nợ {p['name']}."
            else:
                text = f"{p['name']} đang nợ {_money(p['remaining'])}." if p["remaining"] else f"{p['name']} không còn nợ."
            return _ok(text, **data)
        kind = "nhà cung cấp" if payable else "khách"
        listed = "; ".join(
            f"{describe_option(p)} {_money(p['remaining'])}" for p in people[:TOP_LIMIT]
        )
        more = len(people) - TOP_LIMIT
        return _ok(
            f"Có {len(people)} {kind} khớp tên '{name}': {listed}" + (f" và {more} người khác." if more > 0 else "."),
            **data,
        )

    # ------------------------------------------------------------------ Tồn kho
    @classmethod
    def _restock(cls, db: Session, user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        from app.services.restock_service import RestockService, cover_days_from_text

        found = RestockService.suggest(db, user_id, cover_days_from_text(payload.get("input_text")))
        # Câu trả lời bằng giọng nói không đi qua CostGuardRoute nên không kèm giá nhập
        items = [{k: v for k, v in i.items() if k != "last_import_price"} for i in found["items"]]
        name = str(payload.get("product") or "").strip()
        if name and found["supported"]:
            # "nên nhập bao nhiêu bia": chỉ trả lời về món được hỏi
            key = f" {normalize_name(name)} "
            items = [i for i in items if key in f" {normalize_name(i['product_name'])} "]
            if items:
                listed = ", ".join(cls._qty_text({**i, "quantity": i["suggest_quantity"], "unit": i["suggest_unit"]}) for i in items[:TOP_LIMIT])
                found["message"] = f"Để đủ bán {found['cover_days']} ngày tới, nên nhập {listed}."
            else:
                found["message"] = f"Chưa cần nhập '{name}': còn đủ bán {found['cover_days']} ngày tới hoặc chưa đủ số liệu bán hàng."
            found["not_enough_data"], found["dishes_without_bom"] = [], []
        return {**found, "items": items[:10], "total": len(items)}

    @staticmethod
    def _last_import_dates(db: Session, user_id: int, product_ids: List[int]) -> Dict[int, Any]:
        """{product_id: ngày nhập gần nhất}. Nhập kho không gắn giao dịch thì lấy ngày ghi phiếu."""
        moved_at = func.coalesce(Transaction.transaction_date, InventoryTransaction.created_at)
        rows = (
            db.query(InventoryTransaction.product_id, func.max(moved_at))
            .outerjoin(Transaction, InventoryTransaction.transaction_id == Transaction.transaction_id)
            .outerjoin(Intent, Transaction.intent_id == Intent.intent_id)
            .filter(
                InventoryTransaction.user_id == user_id,
                InventoryTransaction.inventory_type == "IN",
                InventoryTransaction.product_id.in_(product_ids),
                or_(InventoryTransaction.transaction_id.is_(None), Intent.intent_name.in_(STOCK_IN_INTENTS)),
            )
            .group_by(InventoryTransaction.product_id)
            .all()
        )
        return {pid: at for pid, at in rows if at}

    @classmethod
    def _in_stock(cls, db: Session, user_id: int) -> Dict[str, Any]:
        """Hàng đang còn trong kho kèm ngày nhập gần nhất, món nhập lâu nhất đứng trước."""
        from app.repositories.product_repository import get_products_with_stock

        rows = [p for p in get_products_with_stock(db, user_id) if float(p.get("stock_quantity") or 0) > 0]
        dates = cls._last_import_dates(db, user_id, [p["product_id"] for p in rows]) if rows else {}
        rows.sort(key=lambda p: (p["product_id"] not in dates, str(dates.get(p["product_id"], "")), p["name"] or ""))
        products = []
        for p in rows[:10]:
            quantity, minimum = float(p["stock_quantity"]), float(p.get("min_quantity") or 0)
            at = dates.get(p["product_id"])
            products.append({
                "product_id": p["product_id"], "product_name": p["name"], "default_unit": p["default_unit"],
                "unit_price": p["unit_price"], "quantity": quantity, "min_quantity": minimum,
                "stock_status": "LOW" if minimum > 0 and quantity <= minimum else "IN",
                "last_import_date": at.strftime("%Y-%m-%d") if at else None,
            })
        data = {"keyword": "", "total": len(rows), "products": products, "stock_view": "in_stock"}
        if not rows:
            return _ok("Trong kho không còn món nào.", **data)

        def describe(p: Dict[str, Any]) -> str:
            at = dates.get(p["product_id"])
            when = f"nhập gần nhất {at.strftime('%d/%m/%Y')}" if at else "chưa có lần nhập"
            return f"{cls._qty_text({**p, 'unit': p['default_unit']})} ({when})"

        listed = "; ".join(describe(p) for p in products[:TOP_LIMIT])
        more = len(rows) - TOP_LIMIT
        return _ok(f"Còn {len(rows)} món chưa bán hết: {listed}" + (f" và {more} món khác." if more > 0 else "."), **data)

    @classmethod
    def _low_stock(cls, db: Session, user_id: int) -> Dict[str, Any]:
        from app.services.stock_alert_service import StockAlertService

        found = StockAlertService.get_stock_alerts(db=db, user_id=user_id)
        alerts = found.get("data") or []
        products = [
            {
                "product_id": a["product_id"], "product_name": a["product_name"], "default_unit": a["default_unit"],
                "unit_price": a["unit_price"], "quantity": a["current_stock"], "min_quantity": a["min_quantity"],
                "stock_status": "OUT" if a["alert_type"] == "OUT_OF_STOCK" else "LOW",
            }
            for a in alerts[:10]
        ]
        out = sum(1 for a in alerts if a["alert_type"] == "OUT_OF_STOCK")
        data = {"keyword": "", "total": len(alerts), "products": products}
        if not alerts:
            return _ok("Không có mặt hàng nào hết hoặc sắp hết.", **data)
        names = ", ".join(p["product_name"] for p in products[:TOP_LIMIT])
        more = len(alerts) - TOP_LIMIT
        return _ok(
            f"{out} món đã hết, {len(alerts) - out} món sắp hết: {names}" + (f" và {more} món khác." if more > 0 else "."),
            **data,
        )
