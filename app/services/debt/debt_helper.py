from datetime import datetime
from decimal import Decimal
import threading
import time
from typing import Optional, Dict, Any, List, Tuple
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.models.account_model import Account
from app.models.intent_model import Intent

INTENT_ALIASES = {
    "tra_no_nha_cung_cap": [
        "tra_no_nha_cung_cap",
        "tra_no_cung_cap",
        "tra_no_phai_tra",
        "tra_no_ncc",
        "thu_no_nha_cung_cap",
    ],
    "thu_no_khach_hang": [
        "thu_no_khach_hang",
        "thu_no_phai_thu",
        "thu_no_khach",
    ],
    "ghi_no_nha_cung_cap": [
        "ghi_no_nha_cung_cap",
        "ghi_no_cung_cap",
        "ghi_no_phai_tra",
        "ncc_ghi_no",
    ],
    "ghi_no_khach_hang": [
        "ghi_no_khach_hang",
        "ghi_no_phai_thu",
        "khach_ghi_no",
    ],
}

# Cache bảng Intent (chỉ ~10 dòng cố định) theo bind/engine để tránh N+1 query mỗi lần ghi/thu nợ
_INTENT_CACHE_TTL_SECONDS = 300.0
_intent_cache_lock = threading.Lock()
_intent_cache: Dict[int, Tuple[float, List[Tuple[int, str, str]]]] = {}


def _load_intents_cached(db: Session) -> List[Tuple[int, str, str]]:
    bind_key = id(db.get_bind())
    now = time.monotonic()
    with _intent_cache_lock:
        cached = _intent_cache.get(bind_key)
        if cached and cached[0] > now and cached[1]:
            return cached[1]

    rows = [
        (int(i.intent_id), str(i.intent_name or ""), str(i.intent_type or ""))
        for i in db.query(Intent.intent_id, Intent.intent_name, Intent.intent_type).all()
    ]
    if rows:
        with _intent_cache_lock:
            _intent_cache[bind_key] = (now + _INTENT_CACHE_TTL_SECONDS, rows)
    return rows


def _get_intent_id(db: Session, intent_name: str, fallback_type: str = "DEBT") -> Optional[int]:
    """
    Tra cứu intent_id theo tên intent và các tên đồng nghĩa (alias) từ cache bảng Intent.
    """
    intents = _load_intents_cached(db)
    if not intents:
        return None

    target = (intent_name or "").strip().lower()
    by_name = {name.lower(): iid for iid, name, _ in intents}

    if target in by_name:
        return by_name[target]

    for _group_key, aliases in INTENT_ALIASES.items():
        lower_aliases = [a.lower() for a in aliases]
        if target in lower_aliases:
            for alias in lower_aliases:
                if alias in by_name:
                    return by_name[alias]

    is_payment = any(k in target for k in ["tra_no", "thu_no", "pay", "collect"])
    same_type = [(iid, name) for iid, name, itype in intents if itype == fallback_type]
    if is_payment:
        for iid, name in same_type:
            lname = name.lower()
            if "tra_no" in lname or "thu_no" in lname:
                return iid

    if same_type:
        return same_type[0][0]

    return intents[0][0]


_BANK_METHOD_ALIASES = {"bank", "transfer", "chuyển khoản", "chuyen khoan", "chuyen_khoan", "ngân hàng", "ngan hang", "ck"}
_WALLET_METHOD_ALIASES = {"e-wallet", "ewallet", "momo", "zalopay", "ví điện tử", "vi dien tu"}
_DEFAULT_ACCOUNT_NAMES = {"CASH": "Tiền mặt", "BANK": "Ngân hàng", "E-WALLET": "Ví điện tử"}


def _resolve_user_account(
    db: Session,
    user_id: int,
    account_id: Optional[int] = None,
    payment_method: Optional[str] = None,
    for_update: bool = True,
) -> Account:
    """
    Tìm (hoặc khởi tạo trong cùng transaction) tài khoản thanh toán thuộc đúng `user_id`.
    - Nếu `account_id` thuộc đúng `user_id` và đang active -> dùng tài khoản đó.
    - Nếu `payment_method` được gửi, hoặc `account_id` để trống / gửi mặc định cũ (1 = Tiền mặt, 2 = Ngân hàng)
      từ app mobile -> tự lấy tài khoản cùng loại (`CASH` / `BANK`) của chính `user_id`, chưa có thì `flush()` tạo mới
      (không gọi `commit()` sớm để giữ nguyên tính nguyên tử của giao dịch công nợ).
    - Nếu truyền `account_id` cụ thể khác (không phải 1/2) thuộc user khác -> trả 404 (cô lập multi-tenant).
    """
    from app.repositories.debt_repository import DebtRepository

    if account_id is not None:
        acc = DebtRepository.get_account_by_id_and_user(
            account_id=account_id, user_id=user_id, db=db, for_update=for_update
        )
        if acc and acc.is_active:
            return acc

    pm = (payment_method or "").strip().lower()
    if pm:
        if pm in _BANK_METHOD_ALIASES:
            target_type = "BANK"
        elif pm in _WALLET_METHOD_ALIASES:
            target_type = "E-WALLET"
        else:
            target_type = "CASH"
    elif account_id is None or account_id == 1:
        target_type = "CASH"
    elif account_id == 2:
        target_type = "BANK"
    else:
        raise HTTPException(
            status_code=404,
            detail=f"Tài khoản {account_id} không tồn tại hoặc đã bị vô hiệu hóa",
        )

    query = db.query(Account).filter(
        Account.user_id == user_id,
        Account.account_type == target_type,
        Account.is_active == True,
    )
    if for_update:
        query = query.with_for_update()
    existing = query.order_by(Account.account_id.asc()).first()
    if existing:
        return existing

    now = datetime.now()
    created = Account(
        user_id=user_id,
        account_name=_DEFAULT_ACCOUNT_NAMES.get(target_type, "Tiền mặt"),
        account_type=target_type,
        balance=Decimal("0"),
        currency="VND",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db.add(created)
    db.flush()
    return created


class DebtHelperMixin:
    @staticmethod
    def format_debt(result) -> Optional[Dict[str, Any]]:
        if not result:
            return None

        if hasattr(result, "_mapping"):
            debt = result[0]
            customer_name = result._mapping.get("customer_name")
            supplier_name = result._mapping.get("supplier_name")
        elif isinstance(result, (list, tuple)):
            debt = result[0]
            if len(result) > 2:
                customer_name = result[1]
                supplier_name = result[2]
            elif len(result) == 2:
                if getattr(debt, "direction", None) == "PAYABLE" or getattr(debt, "supplier_id", None):
                    customer_name = None
                    supplier_name = result[1]
                else:
                    customer_name = result[1]
                    supplier_name = None
            else:
                customer_name = None
                supplier_name = None
        else:
            debt = result
            customer_name = None
            supplier_name = None

        if customer_name is None:
            customer = getattr(debt, "customer", None)
            customer_name = getattr(customer, "customer_name", None) if customer else None

        if supplier_name is None:
            supplier = getattr(debt, "supplier", None)
            supplier_name = getattr(supplier, "supplier_name", None) if supplier else None

        orig_amt = float(debt.original_amount) if debt.original_amount is not None else 0.0
        rem_debt = float(debt.remaining_debt) if debt.remaining_debt is not None else 0.0

        return {
            "debt_id": debt.debt_id,
            "transaction_id": debt.transaction_id,
            "user_id": debt.user_id,
            "customer_id": debt.customer_id,
            "customer_name": customer_name,
            "supplier_id": debt.supplier_id,
            "supplier_name": supplier_name,
            "direction": debt.direction,
            "original_amount": orig_amt,
            "remaining_debt": rem_debt,
            "total_debt": orig_amt,
            "status": debt.status,
            "created_at": debt.created_at,
            "updated_at": debt.updated_at,
        }
