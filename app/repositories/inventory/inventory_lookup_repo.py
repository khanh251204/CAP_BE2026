from decimal import Decimal
from typing import Optional, List
from datetime import datetime
from sqlalchemy.orm import Session

from app.models.supplier_model import Supplier
from app.models.customer_model import Customer
from app.models.product_model import Product


class AmbiguousMatchError(ValueError):
    """Tên tìm kiếm khớp nhiều bản ghi: phải hỏi lại người dùng, không tự chọn bừa."""

    def __init__(
        self, kind: str, query: str, candidates: List[str],
        party_kind: Optional[str] = None, options: Optional[List[dict]] = None,
    ):
        self.kind = kind
        # Khách / nhà cung cấp trùng tên: "customer" | "supplier" + danh sách để app cho người dùng chọn
        self.party_kind = party_kind
        self.options = options or []
        self.query = query
        self.candidates = candidates
        shown = ", ".join(f"'{c}'" for c in candidates[:5])
        hint = "Bạn muốn ghi cho ai?" if party_kind else "Vui lòng nói rõ tên hơn."
        super().__init__(f"Có nhiều {kind} khớp với '{query}': {shown}. {hint}")


MAX_FUZZY_CANDIDATES = 6


class InventoryLookupRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_supplier_by_name(self, user_id: int, name: str) -> Optional[Supplier]:
        """Tìm nhà cung cấp theo tên / tên kèm mô tả. Nhiều người khớp -> AmbiguousMatchError."""
        from app.services.party_match_service import SUPPLIER, find_party
        return find_party(self.db, user_id, SUPPLIER, name)

    # Tên cũ: trước đây get_supplier_by_name lấy bản ghi đầu tiên nên phải có bản "strict" riêng
    get_supplier_by_name_strict = get_supplier_by_name

    def create_supplier(
        self,
        user_id: int,
        supplier_name: str,
        note: Optional[str] = None
    ) -> Supplier:
        # Dùng lại nhà cung cấp đã có (so khớp đã chuẩn hóa) thay vì tạo trùng
        from app.services.duplicate_guard import get_or_create_supplier_by_name
        return get_or_create_supplier_by_name(self.db, user_id, supplier_name, note=note)

    def get_customer_by_name(self, user_id: int, name: str) -> Optional[Customer]:
        """Tìm khách hàng theo tên / tên kèm mô tả. Nhiều người khớp -> AmbiguousMatchError."""
        from app.services.party_match_service import CUSTOMER, find_party
        return find_party(self.db, user_id, CUSTOMER, name)

    def get_product_id_by_name(self, user_id: int, name: str) -> Optional[int]:
        """
        Tìm sản phẩm đang kinh doanh (is_active) theo tên: khớp chính xác trước,
        sau đó khớp gần đúng. Nếu gần đúng ra nhiều kết quả -> AmbiguousMatchError.
        """
        if not name:
            return None
        clean_name = name.strip()
        active = Product.is_active == True  # noqa: E712
        # Khớp chính xác theo cùng quy tắc chặn trùng (hoa/thường, khoảng trắng, vị trí dấu thanh...)
        from app.services.duplicate_guard import find_duplicate_product
        exact = find_duplicate_product(self.db, user_id, clean_name)
        if exact:
            return exact.product_id

        matches = (
            self.db.query(Product)
            .filter(
                Product.user_id == user_id,
                active,
                Product.product_name.ilike(f"%{clean_name}%"),
            )
            .limit(MAX_FUZZY_CANDIDATES)
            .all()
        )
        if len(matches) > 1:
            raise AmbiguousMatchError("sản phẩm", clean_name, [p.product_name for p in matches])
        return matches[0].product_id if matches else None

    def get_user_units(self, user_id: int, limit: int = 8) -> List[str]:
        """Các đơn vị tính khác nhau đang dùng trong danh mục sản phẩm (đang kinh doanh) của user."""
        rows = (
            self.db.query(Product.default_unit)
            .filter(
                Product.user_id == user_id,
                Product.is_active.isnot(False),
                Product.default_unit.isnot(None),
                Product.default_unit != "",
            )
            .distinct()
            .limit(limit)
            .all()
        )
        return [r[0] for r in rows]

    def get_product_by_id(self, user_id: int, product_id: int) -> Optional[Product]:
        return (
            self.db.query(Product)
            .filter(
                Product.user_id == user_id,
                Product.product_id == product_id,
            )
            .first()
        )

    def lock_product(self, user_id: int, product_id: int) -> Optional[Product]:
        """
        Khóa dòng Product (SELECT ... FOR UPDATE) trước khi đọc/ghi tồn kho.
        Các giao dịch đồng thời trên cùng sản phẩm sẽ phải xếp hàng chờ,
        nên tồn kho đọc ra luôn là giá trị mới nhất (chống race condition).
        """
        return (
            self.db.query(Product)
            .filter(
                Product.user_id == user_id,
                Product.product_id == product_id,
            )
            .with_for_update()
            .first()
        )

    def get_product_price(self, user_id: int, product_id: int) -> Optional[Decimal]:
        product = self.get_product_by_id(user_id=user_id, product_id=product_id)
        if product and product.unit_price is not None and float(product.unit_price) > 0:
            return Decimal(str(product.unit_price))
        return None

    def get_product_by_name_and_unit(self, user_id: int, name: str, unit: str):
        query = (
            self.db.query(Product)
            .filter(
                Product.user_id == user_id,
                Product.product_name.ilike(f"%{name}%"),
            )
        )
        if unit:
            query = query.filter(Product.default_unit.ilike(unit))
        return query.first()

    # Compatibility alias
    get_product = get_product_by_id
