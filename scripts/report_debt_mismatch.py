"""
Tìm giao dịch / công nợ có thể đã bị lệch do lỗi sửa - xoá đơn ghi nợ (trước 2026-12-07).

CHỈ ĐỌC, không sửa dữ liệu. Mỗi dòng cần đối chiếu với thực tế rồi mới chỉnh tay.
Không phát hiện được: số dư bị trừ dư do XOÁ đơn trả một phần (đơn đã mất, không còn số liệu) —
phải đối chiếu số dư tài khoản với tiền thực tế.

Cách dùng:
    python scripts/report_debt_mismatch.py
    python scripts/report_debt_mismatch.py --user 12
"""
import os
import sys
from collections import defaultdict
from decimal import Decimal

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.configs.database import SessionLocal
from app.models.debt_model import Debt
from app.models.debt_payment_model import DebtPayment
from app.models.intent_model import Intent
from app.models.transaction_model import Transaction

GOODS_ORDER_INTENTS = {"ban_hang", "mua_hang", "nhap_hang"}
DEBT_PAYMENT_INTENTS = {
    "thu_no_khach_hang", "thu_no_phai_thu", "thu_no_khach",
    "tra_no_nha_cung_cap", "tra_no_phai_tra", "tra_no_cung_cap", "tra_no_ncc",
}

TITLES = {
    "inflated": "Đơn trả một phần nhưng nợ bằng cả tổng đơn (nghi do sửa đơn)",
    "paid_with_debt": "Đơn ghi 'đã trả' nhưng vẫn còn nợ (nghi cộng tiền 2 lần)",
    "unpaid_no_debt": "Đơn 'chưa trả' nhưng không có khoản nợ nào",
    "orphan_receipt": "Phiếu thu / trả nợ không còn gắn với khoản nợ nào",
    "debt_math": "Khoản nợ có số còn lại khác (tiền gốc - đã thu/trả)",
}


def _money(value) -> str:
    return f"{int(Decimal(str(value or 0))):,}đ".replace(",", ".")


def find_issues(db, user_id=None) -> dict:
    """{loại lỗi: [dòng mô tả]}. Chỉ SELECT."""
    def scoped(model):
        q = db.query(model)
        return q.filter(model.user_id == user_id) if user_id else q

    intents = {i.intent_id: (i.intent_name or "").lower().strip() for i in db.query(Intent).all()}
    transactions = {t.transaction_id: t for t in scoped(Transaction).all()}
    # Kể cả khoản đã xoá mềm khỏi sổ nợ
    debts = scoped(Debt).execution_options(include_deleted=True).all()

    payments_of_debt = defaultdict(list)
    receipts = set()
    for p in db.query(DebtPayment).all():
        payments_of_debt[p.debt_id].append(p)
        receipts.add(p.transaction_id)

    debts_of_tx = defaultdict(list)
    for d in debts:
        if d.transaction_id is not None:
            debts_of_tx[d.transaction_id].append(d)

    issues = {key: [] for key in TITLES}

    def head(t):
        when = t.transaction_date.strftime("%d/%m/%Y %H:%M") if t.transaction_date else "?"
        return f"user {t.user_id} | GD #{t.transaction_id} {intents.get(t.intent_id, '?')} {when} | tổng {_money(t.total_amount)}"

    for t in transactions.values():
        intent = intents.get(t.intent_id, "")
        own = debts_of_tx.get(t.transaction_id, [])
        total = Decimal(str(t.total_amount or 0))
        owed = sum((Decimal(str(d.remaining_debt or 0)) for d in own), Decimal("0"))

        if (intent in GOODS_ORDER_INTENTS and t.payment_status == "PARTIAL" and len(own) == 1
                and Decimal(str(own[0].original_amount or 0)) >= total
                and not payments_of_debt.get(own[0].debt_id)):
            issues["inflated"].append(f"{head(t)} | nợ #{own[0].debt_id} gốc {_money(own[0].original_amount)}")

        if t.payment_status == "PAID" and owed > 0:
            ids = ", ".join(f"#{d.debt_id}" for d in own)
            issues["paid_with_debt"].append(f"{head(t)} | nợ {ids} còn {_money(owed)}")

        if intent in GOODS_ORDER_INTENTS and t.payment_status == "PENDING" and not own and total > 0:
            issues["unpaid_no_debt"].append(head(t))

        if intent in DEBT_PAYMENT_INTENTS and t.transaction_id not in receipts:
            issues["orphan_receipt"].append(head(t))

    for d in debts:
        paid = sum((Decimal(str(p.amount or 0)) for p in payments_of_debt.get(d.debt_id, [])), Decimal("0"))
        expected = Decimal(str(d.original_amount or 0)) - paid
        if Decimal(str(d.remaining_debt or 0)) != expected:
            issues["debt_math"].append(
                f"user {d.user_id} | nợ #{d.debt_id} gốc {_money(d.original_amount)}, đã thu/trả {_money(paid)}, "
                f"còn lại ghi {_money(d.remaining_debt)} (đúng ra {_money(expected)})"
            )

    return issues


def report(user_id=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # console Windows mặc định không in được tiếng Việt
    db = SessionLocal()
    try:
        url = db.get_bind().url
        print(f"DB: {url.host}/{url.database}  (chỉ đọc)")
        issues = find_issues(db, user_id)
        for key, title in TITLES.items():
            rows = issues[key]
            print(f"\n== {title}: {len(rows)}")
            for row in rows:
                print("  " + row)
        print(f"\nTổng cộng {sum(len(r) for r in issues.values())} dòng cần đối chiếu.")
        print("Lưu ý: số dư bị lệch do XOÁ đơn trả một phần không phát hiện được từ dữ liệu.")
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    report(int(args[args.index("--user") + 1]) if "--user" in args else None)
