"""Kiểm hóa đơn XML cho một cửa hàng: thêm đối chiếu trùng và nhà cung cấp, lưu lại kết quả."""
import hashlib
import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.ai.ocr.text_utils import strip_accents
from app.models.checked_invoice_model import CheckedInvoice
from app.models.supplier_model import Supplier
from app.services.invoice import xml_invoice as xi

logger = logging.getLogger(__name__)

MAX_ITEMS_SHOWN = 100


def _tax(code: Optional[str]) -> str:
    return "".join(c for c in (code or "") if c.isdigit())


def _name(text: Optional[str]) -> str:
    return " ".join(strip_accents(text or "").lower().split())


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value.isoformat()


def _supplier_findings(db: Session, user_id: int, seller: Dict[str, Any]) -> List[Dict[str, str]]:
    code, name = _tax(seller["tax_code"]), _name(seller["name"])
    rows = db.query(Supplier.supplier_name, Supplier.tax_code).filter(Supplier.user_id == user_id).all()
    known = next((r for r in rows if code and _tax(r.tax_code) == code), None)
    if known:
        return [xi._finding(xi.OK, "supplier_known", "Đúng nhà cung cấp trong danh bạ", f"Mã số thuế khớp với {known.supplier_name}.")]
    other = next((r for r in rows if name and _name(r.supplier_name) == name and _tax(r.tax_code)), None)
    if other and code:
        return [xi._finding(xi.REVIEW, "supplier_tax_code", "Mã số thuế khác với danh bạ",
                            f"Bạn đang lưu {other.supplier_name} với mã {other.tax_code}, hóa đơn ghi {seller['tax_code']}.")]
    return []


def _duplicate_findings(db: Session, user_id: int, inv: Dict[str, Any], file_hash: str) -> List[Dict[str, str]]:
    if not (inv["seller"]["tax_code"] and inv["symbol"] and inv["invoice_no"]):
        return []
    old = (
        db.query(CheckedInvoice)
        .filter(CheckedInvoice.user_id == user_id, CheckedInvoice.seller_tax_code == inv["seller"]["tax_code"],
                CheckedInvoice.symbol == inv["symbol"], CheckedInvoice.invoice_no == inv["invoice_no"],
                CheckedInvoice.file_hash != file_hash)
        .order_by(CheckedInvoice.check_id.desc()).first()
    )
    if not old:
        return []
    when = f"{old.checked_at:%d/%m/%Y}"
    if old.total_amount is not None and inv["total"] is not None and old.total_amount != inv["total"]:
        return [xi._finding(xi.SERIOUS, "duplicate_changed", "Trùng số hóa đơn nhưng khác số tiền",
                            f"Ngày {when} bạn đã kiểm hóa đơn này với tổng {xi.money(old.total_amount)}, file này ghi {xi.money(inv['total'])}.")]
    return [xi._finding(xi.REVIEW, "duplicate", "Hóa đơn này đã kiểm trước đó",
                        f"Bạn đã kiểm ngày {when}. Đừng ghi sổ hai lần.")]


def _view(row: CheckedInvoice) -> Dict[str, Any]:
    return {**json.loads(row.result), "check_id": row.check_id, "checked_at": row.checked_at.isoformat()}


class InvoiceCheckService:

    @staticmethod
    def check(db: Session, user_id: int, data: bytes) -> Dict[str, Any]:
        parsed = xi.check(data)
        inv, findings = parsed["invoice"], parsed["findings"]
        findings += _supplier_findings(db, user_id, inv["seller"])
        file_hash = hashlib.sha256(data).hexdigest()
        key = {"user_id": user_id, "file_hash": file_hash}
        saved = True
        try:
            findings += _duplicate_findings(db, user_id, inv, file_hash)
        except (OperationalError, ProgrammingError) as e:   # DB chưa tạo bảng: vẫn trả kết quả kiểm
            db.rollback()
            logger.warning("[Invoice] Chưa có bảng Checked_Invoice, không đối chiếu trùng: %s", type(e).__name__)
            saved = False
        total_items = len(inv["items"])
        inv["items"] = inv["items"][:MAX_ITEMS_SHOWN]
        result = json.loads(json.dumps({"level": xi.overall(findings), "invoice": {**inv, "item_count": total_items},
                                        "findings": findings}, default=_json, ensure_ascii=False))
        if not saved:
            return {**result, "check_id": None, "checked_at": datetime.now().isoformat()}
        # Kiểm lại đúng file cũ thì cập nhật dòng cũ
        row = db.query(CheckedInvoice).filter_by(**key).first() or CheckedInvoice(**key)
        row.seller_tax_code, row.form_no = (inv["seller"]["tax_code"] or "")[:20] or None, (inv["form_no"] or "")[:5] or None
        row.symbol, row.invoice_no = (inv["symbol"] or "")[:20] or None, (inv["invoice_no"] or "")[:20] or None
        row.issued_date, row.total_amount = inv["date"], inv["total"]
        row.level, row.result, row.checked_at = result["level"], json.dumps(result, ensure_ascii=False), datetime.now()
        db.add(row)
        try:
            db.commit()
        except IntegrityError:                              # bấm hai lần cùng lúc: dòng kia đã lưu cùng kết quả
            db.rollback()
            row = db.query(CheckedInvoice).filter_by(**key).first()
        return _view(row)

    @staticmethod
    def history(db: Session, user_id: int, limit: int) -> List[Dict[str, Any]]:
        rows = (db.query(CheckedInvoice).filter(CheckedInvoice.user_id == user_id)
                .order_by(CheckedInvoice.checked_at.desc(), CheckedInvoice.check_id.desc()).limit(limit).all())
        return [_view(r) for r in rows]

    @staticmethod
    def delete(db: Session, user_id: int, check_id: int) -> None:
        db.query(CheckedInvoice).filter_by(user_id=user_id, check_id=check_id).delete()
        db.commit()
