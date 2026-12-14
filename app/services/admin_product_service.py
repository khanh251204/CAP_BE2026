"""
Admin Product Management — Service Layer

Provides cross-user product listing, search, filtering, server-side pagination,
detailed product view, and status updates for administrators.
"""
from datetime import datetime
from math import ceil
from typing import Optional, Dict, List

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, desc, or_, case

from app.models.product_model import Product
from app.models.user_model import User
from app.models.inventory_model import InventoryTransaction
from app.models.transactionDetail_model import TransactionDetail
from app.repositories.inventory.inventory_stock_repo import InventoryStockRepository
from app.utils.vn_search import vn_ilike


class AdminProductService:

    @staticmethod
    def get_summary(
        db: Session,
        search: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, int]:
        """
        Thống kê số sản phẩm theo trạng thái và loại hàng.
        Nhận cùng `search` / `user_id` với danh sách để thẻ KPI khớp với bảng đang lọc.
        """
        type_col = func.upper(Product.product_type)
        stmt = select(Product.is_active, type_col, func.count()).select_from(Product)
        stmt = _apply_owner_search(stmt, search=search, user_id=user_id)
        rows = db.execute(stmt.group_by(Product.is_active, type_col)).all()

        result = {"total": 0, "active": 0, "inactive": 0, "resale": 0, "raw_material": 0, "finished_good": 0}
        type_keys = {"RESALE": "resale", "RAW_MATERIAL": "raw_material", "FINISHED_GOOD": "finished_good"}
        for is_active, ptype, count in rows:
            n = int(count or 0)
            result["total"] += n
            if is_active is True:
                result["active"] += n
            elif is_active is False:
                result["inactive"] += n
            key = type_keys.get(str(ptype or ""))
            if key:
                result[key] += n
        return result

    @staticmethod
    def list_products(
        db: Session,
        page: int = 1,
        limit: int = 20,
        search: Optional[str] = None,
        product_type: Optional[str] = None,
        is_active: Optional[bool] = None,
        user_id: Optional[int] = None,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        stock_status: Optional[str] = None,
    ) -> Dict:
        # === Base query ===
        # Tồn kho lấy kèm trong cùng câu truy vấn (không truy vấn riêng cho từng sản phẩm)
        stock_col = _latest_stock_column()
        stmt = select(Product, stock_col).options(joinedload(Product.user))
        count_stmt = select(func.count()).select_from(Product)

        # === Filter: user_id + search (tên SP, đơn vị, chủ sở hữu, cửa hàng — hỗ trợ không dấu) ===
        stmt = _apply_owner_search(stmt, search=search, user_id=user_id)
        count_stmt = _apply_owner_search(count_stmt, search=search, user_id=user_id)
        user_joined = bool(search and search.strip())

        # === Filter: product_type ===
        if product_type:
            pt_val = product_type.strip().upper()
            stmt = stmt.filter(func.upper(Product.product_type) == pt_val)
            count_stmt = count_stmt.filter(func.upper(Product.product_type) == pt_val)

        # === Filter: is_active ===
        if is_active is not None:
            stmt = stmt.filter(Product.is_active == is_active)
            count_stmt = count_stmt.filter(Product.is_active == is_active)

        # === Filter: còn hàng / hết hàng ===
        if stock_status in ("in_stock", "out_of_stock"):
            condition = stock_col > 0 if stock_status == "in_stock" else stock_col <= 0
            stmt = stmt.filter(condition)
            count_stmt = count_stmt.filter(condition)

        # === Count total ===
        total = db.scalar(count_stmt) or 0

        # === Sorting ===
        if sort_by in ("owner_name", "user_name", "store_name") and not user_joined:
            stmt = stmt.join(Product.user, isouter=True)
            count_stmt = count_stmt.join(User, Product.user_id == User.user_id, isouter=True)
            user_joined = True

        sort_col = _resolve_sort_column(sort_by)
        order_fn = desc if sort_order.lower() == "desc" else lambda c: c.asc()
        stmt = stmt.order_by(order_fn(sort_col), desc(Product.product_id))

        # === Pagination ===
        offset = (page - 1) * limit
        stmt = stmt.offset(offset).limit(limit)

        rows = db.execute(stmt).unique().all()
        total_pages = ceil(total / limit) if limit > 0 else 0

        # === Serialize items with stock calculation ===
        items = []
        for p, stock in rows:
            user_obj = p.user
            if user_obj is None and p.user_id:
                user_obj = db.query(User).filter(User.user_id == p.user_id).first()
            items.append(_serialize_product_item(p, stock_quantity=float(stock or 0), user=user_obj))

        return {
            "items": items,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "total_pages": total_pages,
            }
        }

    @staticmethod
    def get_product_detail(
        db: Session,
        product_id: int,
    ) -> Dict:
        stmt = (
            select(Product)
            .options(joinedload(Product.user))
            .filter(Product.product_id == product_id)
        )
        product = db.scalars(stmt).unique().first()

        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy sản phẩm với ID {product_id}"
            )

        inv_repo = InventoryStockRepository(db)
        stock_quantity = float(inv_repo.get_latest_stock(user_id=product.user_id, product_id=product_id))

        # Totals from InventoryTransaction
        totals_query = (
            db.query(
                func.coalesce(func.sum(case((InventoryTransaction.inventory_type == 'IN', InventoryTransaction.quantity), else_=0)), 0).label("imported"),
                func.coalesce(func.sum(case((InventoryTransaction.inventory_type == 'OUT', InventoryTransaction.quantity), else_=0)), 0).label("sold")
            )
            .filter(InventoryTransaction.product_id == product_id)
            .first()
        )
        total_imported = float(totals_query[0]) if totals_query else 0.0
        total_sold = float(totals_query[1]) if totals_query else 0.0

        # Detail count from TransactionDetail
        tx_count = (
            db.query(func.count(TransactionDetail.detail_id))
            .filter(TransactionDetail.product_id == product_id)
            .scalar() or 0
        )

        user_obj = product.user
        if user_obj is None and product.user_id:
            user_obj = db.query(User).filter(User.user_id == product.user_id).first()

        data = _serialize_product_item(product, stock_quantity=stock_quantity, user=user_obj)
        data.update({
            "total_imported": total_imported,
            "total_sold": total_sold,
            "transaction_count": tx_count,
        })
        return data

    @staticmethod
    def update_product_status(
        db: Session,
        product_id: int,
        is_active: bool,
    ) -> Dict:
        product = db.query(Product).filter(Product.product_id == product_id).first()
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy sản phẩm với ID {product_id}"
            )

        # Bật lại sản phẩm đã ngừng kinh doanh: không được trùng tên với sản phẩm đang bán của cùng user
        if is_active and not product.is_active:
            from app.services.duplicate_guard import ensure_unique_product
            ensure_unique_product(db, product.user_id, product.product_name, exclude_id=product.product_id)

        product.is_active = is_active
        product.updated_at = datetime.now()

        db.commit()
        db.refresh(product)

        status_str = "kích hoạt" if is_active else "ngừng kinh doanh"
        return {
            "success": True,
            "message": f"Đã {status_str} sản phẩm thành công",
            "product_id": product_id,
            "is_active": product.is_active,
        }


# ========================================
# Helper Functions
# ========================================

def _apply_owner_search(stmt, search: Optional[str] = None, user_id: Optional[int] = None):
    """Lọc theo user_id và từ khóa (tên SP, đơn vị, mã SP, chủ sở hữu, cửa hàng) — dùng chung cho list / count / summary."""
    if user_id is not None:
        stmt = stmt.filter(Product.user_id == user_id)

    if search and search.strip():
        from app.models.store_model import Store

        term = search.strip()
        conditions = [
            vn_ilike(Product.product_name, term),
            vn_ilike(Product.default_unit, term),
        ]
        if term.isdigit():
            conditions.append(Product.product_id == int(term))
        stmt = stmt.join(User, Product.user_id == User.user_id, isouter=True)
        conditions.extend([
            vn_ilike(User.full_name, term),
            vn_ilike(User.email, term),
            vn_ilike(User.phone_number, term),
            User.store_rel.has(vn_ilike(Store.store_name, term)),
        ])
        stmt = stmt.filter(or_(*conditions))
    return stmt


def _latest_stock_column():
    """Tồn hiện tại = `quantity_after` của dòng sổ kho mới nhất, giống `get_latest_stock`."""
    latest = (
        select(InventoryTransaction.quantity_after)
        .where(
            InventoryTransaction.user_id == Product.user_id,
            InventoryTransaction.product_id == Product.product_id,
        )
        .order_by(InventoryTransaction.inventory_transaction_id.desc())
        .limit(1)
        .correlate(Product)
        .scalar_subquery()
    )
    return func.coalesce(latest, 0)


def _safe_float(val, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _serialize_user(user: Optional[User]) -> Optional[Dict]:
    if not user:
        return None
    return {
        "user_id": user.user_id,
        "full_name": user.full_name,
        "name": user.full_name,
        "email": user.email,
        "phone_number": user.phone_number,
        "store_name": user.store_name,
        "business_type": user.business_type,
        "role": user.role,
    }


def _serialize_product_item(p: Product, stock_quantity: float = 0.0, user: Optional[User] = None) -> Dict:
    owner_obj = user if user is not None else getattr(p, "user", None)
    owner_dict = _serialize_user(owner_obj)

    owner_name = owner_dict["full_name"] if owner_dict else None
    owner_email = owner_dict["email"] if owner_dict else None
    owner_phone = owner_dict["phone_number"] if owner_dict else None
    store_name = owner_dict["store_name"] if owner_dict else None
    business_type = owner_dict["business_type"] if owner_dict else None

    return {
        "product_id": p.product_id,
        "user_id": p.user_id,
        "user": owner_dict,
        "owner": owner_dict,
        "owner_name": owner_name,
        "user_name": owner_name,
        "owner_email": owner_email,
        "owner_phone": owner_phone,
        "store_name": store_name,
        "business_type": business_type,
        "product_name": p.product_name,
        "product_type": str(getattr(p, "product_type", "RESALE")),
        "img": p.img,
        "default_unit": p.default_unit,
        "unit_price": _safe_float(p.unit_price),
        "min_quantity": _safe_float(p.min_quantity),
        "is_active": p.is_active,
        "stock_quantity": stock_quantity,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
    }


def _resolve_sort_column(sort_by: str):
    mapping = {
        "created_at": Product.created_at,
        "product_name": Product.product_name,
        "unit_price": Product.unit_price,
        "product_id": Product.product_id,
        "owner_name": User.full_name,
        "user_name": User.full_name,
        "store_name": User.store_name,
    }
    return mapping.get(sort_by, Product.created_at)
