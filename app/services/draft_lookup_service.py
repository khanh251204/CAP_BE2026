"""
Tra cứu dữ liệu cho bước lập phiếu nháp của AI (chỉ đọc).

Handler AI (app/ai/intents) không gọi thẳng repository / model: mọi truy vấn đi qua đây.
Mỗi hàm luôn lọc theo user_id của người đang đăng nhập.
"""
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.supplier_model import Supplier
from app.repositories.debt_repository import DebtRepository
from app.repositories.inventory.inventory_lookup_repo import AmbiguousMatchError, InventoryLookupRepository

__all__ = ["AmbiguousMatchError", "DraftLookupService"]


class DraftLookupService:

    @staticmethod
    def find_customer(db: Session, user_id: int, customer_name: str):
        """Khách hàng khớp tên, None nếu chưa có. Khớp nhiều người -> AmbiguousMatchError."""
        return InventoryLookupRepository(db).get_customer_by_name(user_id, str(customer_name))

    @staticmethod
    def find_supplier(db: Session, user_id: int, supplier_name=None, supplier_id=None):
        """Nhà cung cấp theo id hoặc tên, None nếu chưa có. Khớp nhiều tên -> AmbiguousMatchError."""
        if supplier_id:
            return (
                db.query(Supplier)
                .filter(Supplier.user_id == user_id, Supplier.supplier_id == supplier_id)
                .first()
            )
        return InventoryLookupRepository(db).get_supplier_by_name_strict(user_id, str(supplier_name))

    @staticmethod
    def get_debt(db: Session, user_id: int, debt_id: int, direction: str):
        """Một khoản nợ của user theo chiều RECEIVABLE / PAYABLE."""
        return DebtRepository.get_debt_by_id_and_user(db=db, debt_id=debt_id, user_id=user_id, direction=direction)

    @staticmethod
    def get_open_customer_debts(db: Session, user_id: int, customer_id: int) -> List:
        return DebtRepository.get_open_debts_by_customer_and_user(
            db=db, customer_id=customer_id, user_id=user_id, direction="RECEIVABLE"
        )

    @staticmethod
    def get_open_supplier_debts(db: Session, user_id: int, supplier_id: int) -> List:
        return DebtRepository.get_open_debts_by_supplier_and_user(
            db=db, supplier_id=supplier_id, user_id=user_id, direction="PAYABLE"
        )

    @staticmethod
    def get_user_units(db: Session, user_id: int) -> Optional[List[str]]:
        """Các đơn vị tính user đang dùng trong danh mục."""
        return InventoryLookupRepository(db).get_user_units(user_id)
