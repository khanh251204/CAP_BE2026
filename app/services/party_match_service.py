"""
Tìm đúng khách hàng / nhà cung cấp khi có người trùng tên.

Thứ tự nhận diện: trùng nguyên tên -> tên kèm mô tả hoặc số điện thoại ("chị Lan bán bún",
"chị Lan 678") -> tên gần đúng. Còn nhiều người khớp thì ném AmbiguousMatchError kèm danh sách
để người dùng tự chọn; KHÔNG BAO GIỜ lấy đại người đầu tiên vì sẽ cộng nhầm công nợ.
"""
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.customer_model import Customer
from app.models.debt_model import Debt
from app.models.supplier_model import Supplier
from app.services.duplicate_guard import normalize_name, normalize_phone

CUSTOMER = "customer"
SUPPLIER = "supplier"

LABELS = {CUSTOMER: "khách hàng", SUPPLIER: "nhà cung cấp"}
MAX_OPTIONS = 20
# Chữ đệm khi đọc số điện thoại: "chị Lan số cuối 678"
_PHONE_FILLERS = {normalize_name(w) for w in ("số", "điện", "thoại", "đuôi", "cuối", "sđt")}


def _model(kind: str):
    return Customer if kind == CUSTOMER else Supplier


def party_id(row: Any) -> int:
    return row.customer_id if isinstance(row, Customer) else row.supplier_id


def party_name(row: Any) -> str:
    return row.customer_name if isinstance(row, Customer) else row.supplier_name


def mask_phone(phone: Optional[str]) -> Optional[str]:
    """0901234678 -> 090••••678: đủ để nhận ra người quen, không lộ cả số."""
    digits = normalize_phone(phone)
    if not digits:
        return None
    if len(digits) < 7:
        return "•" * max(0, len(digits) - 3) + digits[-3:]
    return f"{digits[:3]}{'•' * (len(digits) - 6)}{digits[-3:]}"


def get_party(db: Session, user_id: int, kind: str, pid: Any) -> Optional[Any]:
    model = _model(kind)
    pk = model.customer_id if kind == CUSTOMER else model.supplier_id
    return db.query(model).filter(model.user_id == user_id, pk == pid).first()


def _matches_qualifier(rest: str, row: Any) -> bool:
    """`rest` là phần nói thêm sau tên. Khớp khi là một cụm trong mô tả, hoặc là số cuối điện thoại."""
    note = normalize_name(getattr(row, "note", None))
    if note:
        # Một chữ lẻ ("chị Lan Anh") dễ là một phần của tên khác: chỉ nhận khi mô tả đúng bằng chữ đó
        if rest == note or (" " in rest and f" {rest} " in f" {note} "):
            return True
    words = [w for w in rest.split(" ") if w not in _PHONE_FILLERS]
    digits = "".join(words)
    phone = normalize_phone(getattr(row, "phone_number", None))
    return bool(phone and re.fullmatch(r"\d{3,}", digits) and phone.endswith(digits))


def _qualified(keyed: List[tuple], query: str) -> List[Any]:
    return [
        r for key, r in keyed
        if key and query.startswith(key + " ") and _matches_qualifier(query[len(key) + 1:], r)
    ]


def match_qualified(db: Session, user_id: int, kind: str, name: Optional[str]) -> List[Any]:
    """Những người khớp "tên + mô tả" hoặc "tên + số cuối điện thoại" (bước 2 của find_party)."""
    rows = db.query(_model(kind)).filter(_model(kind).user_id == user_id).all()
    return _qualified([(normalize_name(party_name(r)), r) for r in rows], normalize_name(name))


def find_party(db: Session, user_id: int, kind: str, name: Optional[str], fuzzy: bool = True) -> Optional[Any]:
    """Trả về đúng một người, None nếu không có ai, hoặc ném AmbiguousMatchError. fuzzy=False: bỏ bước gần đúng."""
    query = normalize_name(name)
    if not query:
        return None
    rows = db.query(_model(kind)).filter(_model(kind).user_id == user_id).all()
    keyed = [(normalize_name(party_name(r)), r) for r in rows]

    exact = [r for key, r in keyed if key == query]
    if exact:
        return _only(db, user_id, kind, name, exact)

    qualified = _qualified(keyed, query)
    if qualified:
        return _only(db, user_id, kind, name, qualified)

    if not fuzzy:
        return None
    column = Customer.customer_name if kind == CUSTOMER else Supplier.supplier_name
    similar = (
        db.query(_model(kind))
        .filter(_model(kind).user_id == user_id, column.ilike(f"%{str(name).strip()}%"))
        .limit(MAX_OPTIONS)
        .all()
    )
    return _only(db, user_id, kind, name, similar) if similar else None


def _only(db: Session, user_id: int, kind: str, name: Any, rows: List[Any]) -> Any:
    if len(rows) == 1:
        return rows[0]
    from app.repositories.inventory.inventory_lookup_repo import AmbiguousMatchError

    options = party_options(db, user_id, kind, rows[:MAX_OPTIONS])
    raise AmbiguousMatchError(
        LABELS[kind], str(name).strip(), [describe_option(o) for o in options], party_kind=kind, options=options
    )


def describe_option(option: Dict[str, Any]) -> str:
    extra = option.get("note") or option.get("phone") or option.get("address")
    return f"{option['name']} ({extra})" if extra else option["name"]


def party_options(db: Session, user_id: int, kind: str, rows: List[Any]) -> List[Dict[str, Any]]:
    """Thông tin đủ để người dùng phân biệt: mô tả, số điện thoại che bớt, địa chỉ, số nợ còn lại."""
    fk = Debt.customer_id if kind == CUSTOMER else Debt.supplier_id
    ids = [party_id(r) for r in rows]
    owed = dict(
        db.query(fk, func.coalesce(func.sum(Debt.remaining_debt), 0))
        .filter(
            Debt.user_id == user_id, fk.in_(ids), Debt.status != "PAID",
            Debt.direction == ("RECEIVABLE" if kind == CUSTOMER else "PAYABLE"),
        )
        .group_by(fk)
        .all()
    )
    return [
        {
            "id": party_id(r),
            "name": party_name(r),
            "note": (r.note or "").strip() or None,
            "phone": mask_phone(r.phone_number),
            "address": (r.address or "").strip() or None,
            "remaining_debt": float(owed.get(party_id(r), 0) or 0),
        }
        for r in rows
    ]


def pick_from_text(options: List[Dict[str, Any]], text: str) -> Optional[Dict[str, Any]]:
    """
    LLM thường chỉ tách "chị Lan" và bỏ phần mô tả. Câu gốc có mô tả đứng NGAY SAU tên của đúng một người
    thì chọn luôn. Không nhận mô tả ở chỗ khác: "bán bún cho chị Lan" là bán hàng, không phải "chị Lan bán bún".
    """
    sentence = f" {normalize_name(re.sub(r'[,.;:!?]', ' ', str(text or '')))} "
    hits = [
        o for o in options
        if o.get("note") and f" {normalize_name(o['name'])} {normalize_name(o['note'])} " in sentence
    ]
    return hits[0] if len(hits) == 1 else None
