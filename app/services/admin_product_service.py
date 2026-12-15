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
from app.models.bom_model import BillOfMaterial
from app.models.user_model import User
from app.models.inventory_model import InventoryTransaction
from app.models.transactionDetail_model import TransactionDetail
from app.models.transaction_model import Transaction
from app.models.intent_model import Intent
from app.services.reports.fifo_cost import PURCHASE_INTENTS
from app.repositories.inventory.inventory_stock_repo import InventoryStockRepository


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
        if user_id is not None:
            stmt = stmt.filter(Product.user_id == user_id)
        if search and search.strip():
            from app.models.store_model import Store

            term = search.strip()
            stmt = stmt.join(User, Product.user_id == User.user_id, isouter=True).filter(or_(
                Product.product_name.ilike(f"%{term}%"),
                User.full_name.ilike(f"%{term}%"),
                User.email.ilike(f"%{term}%"),
                User.store_rel.has(Store.store_name.ilike(f"%{term}%")),
            ))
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
        missing_price: Optional[bool] = None,
        user_id: Optional[int] = None,
        sort_by: str = "created_at",
        sort_order: str = "desc",
        stock_status: Optional[str] = None,
    ) -> Dict:
        # === Base query ===
        stmt = select(Product).options(joinedload(Product.user))
        count_stmt = select(func.count()).select_from(Product)

        user_joined = False

        # === Filter: user_id ===
        if user_id is not None:
            stmt = stmt.filter(Product.user_id == user_id)
            count_stmt = count_stmt.filter(Product.user_id == user_id)

        # === Filter: product_type ===
        if product_type:
            pt_val = product_type.strip().upper()
            stmt = stmt.filter(func.upper(Product.product_type) == pt_val)
            count_stmt = count_stmt.filter(func.upper(Product.product_type) == pt_val)

        # === Filter: is_active ===
        if is_active is not None:
            stmt = stmt.filter(Product.is_active == is_active)
            count_stmt = count_stmt.filter(Product.is_active == is_active)

        # === Filter: missing_price (unit_price <= 0 or NULL) ===
        if missing_price is True:
            no_price_cond = or_(Product.unit_price.is_(None), Product.unit_price <= 0)
            stmt = stmt.filter(no_price_cond)
            count_stmt = count_stmt.filter(no_price_cond)

        # === Search: product_name, owner full_name, email, store_name ===
        if search:
            term = search.strip()
            search_conditions = [
                Product.product_name.ilike(f"%{term}%"),
            ]
            if not user_joined:
                stmt = stmt.join(Product.user, isouter=True)
                count_stmt = count_stmt.join(User, Product.user_id == User.user_id, isouter=True)
                user_joined = True

            from app.models.store_model import Store
            search_conditions.extend([
                User.full_name.ilike(f"%{term}%"),
                User.email.ilike(f"%{term}%"),
                User.store_rel.has(Store.store_name.ilike(f"%{term}%")),
            ])
            stmt = stmt.filter(or_(*search_conditions))
            count_stmt = count_stmt.filter(or_(*search_conditions))

        # === Filter: còn hàng / hết hàng / sắp hết (BE lọc sẵn, Admin không phải tải hết sản phẩm về rồi lọc) ===
        if stock_status in ("in_stock", "out_of_stock", "low_stock"):
            condition = _stock_status_condition(db, stmt, stock_status)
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

        products = db.scalars(stmt).unique().all()
        total_pages = ceil(total / limit) if limit > 0 else 0

        # === Serialize items with stock & BOM (batch queries thay vì N+1) ===
        inv_repo = InventoryStockRepository(db)
        stock_map = inv_repo.get_latest_stocks_batch([(p.user_id, p.product_id) for p in products])
        bom_map = _load_bom_map(db, [p.product_id for p in products])
        producible_map = _attach_producible(inv_repo, products, bom_map)
        purchase_map = _load_latest_purchase_map(db, [p.product_id for p in products])
        items = []
        for p in products:
            user_obj = p.user
            if user_obj is None and p.user_id:
                user_obj = db.query(User).filter(User.user_id == p.user_id).first()
            stock = float(stock_map.get((p.user_id, p.product_id), 0.0))
            items.append(
                _serialize_product_item(
                    p,
                    stock_quantity=stock,
                    user=user_obj,
                    bom_items=bom_map.get(p.product_id, []),
                    purchase=purchase_map.get(p.product_id),
                    producible=producible_map.get(p.product_id),
                )
            )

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

        bom_map = _load_bom_map(db, [product.product_id])
        producible_map = _attach_producible(inv_repo, [product], bom_map)
        purchase_map = _load_latest_purchase_map(db, [product.product_id])
        data = _serialize_product_item(
            product,
            stock_quantity=stock_quantity,
            user=user_obj,
            bom_items=bom_map.get(product.product_id, []),
            purchase=purchase_map.get(product.product_id),
            producible=producible_map.get(product.product_id),
        )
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


def _stock_status_condition(db: Session, base_stmt, stock_status: str):
    """
    Điều kiện lọc theo "số có thể bán" = tồn kho + số phần làm được từ nguyên liệu (cùng cách Admin hiển thị).
    Số phần làm được chỉ tính cho thành phẩm có BOM, nên chỉ cần tính cho các sản phẩm "ứng viên" mà tồn kho
    trong DB chưa đủ để kết luận:
      - out_of_stock: ứng viên = tồn <= 0; hết hàng khi cũng không làm được phần nào
      - in_stock:     tồn > 0 chắc chắn còn hàng; ứng viên = tồn <= 0 nhưng làm được >= 1 phần
      - low_stock:    ứng viên = tồn <= mức tối thiểu (> 0); sắp hết khi 0 < có thể bán <= mức tối thiểu
    """
    stock_col = _latest_stock_column()
    if stock_status == "low_stock":
        cand_cond = (Product.min_quantity > 0) & (stock_col <= Product.min_quantity)
    else:
        cand_cond = stock_col <= 0
    candidates = db.scalars(base_stmt.filter(cand_cond)).unique().all()

    inv_repo = InventoryStockRepository(db)
    bom_map = _load_bom_map(db, [p.product_id for p in candidates])
    producible_map = _attach_producible(inv_repo, candidates, bom_map)

    def producible(p: Product) -> float:
        return float((producible_map.get(p.product_id) or {}).get("quantity") or 0)

    if stock_status == "out_of_stock":
        return Product.product_id.in_([p.product_id for p in candidates if producible(p) <= 0])
    if stock_status == "in_stock":
        return or_(stock_col > 0, Product.product_id.in_([p.product_id for p in candidates if producible(p) > 0]))

    stock_map = inv_repo.get_latest_stocks_batch([(p.user_id, p.product_id) for p in candidates])
    low_ids = []
    for p in candidates:
        available = max(0.0, float(stock_map.get((p.user_id, p.product_id), 0.0))) + producible(p)
        min_qty = float(p.min_quantity or 0)
        if available > 0 and min_qty > 0 and available <= min_qty:
            low_ids.append(p.product_id)
    return Product.product_id.in_(low_ids)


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


def _load_latest_purchase_map(db: Session, product_ids: List[int]) -> Dict[int, Dict]:
    """
    Giá nhập gần nhất của từng sản phẩm: dòng chi tiết mới nhất của giao dịch nhập / mua hàng
    (cùng cách lấy với `latest_purchase_price` khi tính giá vốn). 1 truy vấn cho cả trang.
    """
    ids = [pid for pid in set(product_ids) if pid]
    if not ids:
        return {}
    ranked = (
        select(
            TransactionDetail.product_id.label("product_id"),
            TransactionDetail.unit_price.label("unit_price"),
            TransactionDetail.unit.label("unit"),
            Transaction.transaction_date.label("purchased_at"),
            func.row_number().over(
                partition_by=TransactionDetail.product_id,
                order_by=(Transaction.transaction_date.desc(), TransactionDetail.detail_id.desc()),
            ).label("rn"),
        )
        .join(Transaction, TransactionDetail.transaction_id == Transaction.transaction_id)
        .join(Intent, Transaction.intent_id == Intent.intent_id)
        .where(
            TransactionDetail.product_id.in_(ids),
            Intent.intent_name.in_(PURCHASE_INTENTS),
            TransactionDetail.unit_price.isnot(None),
        )
        .subquery()
    )
    rows = db.execute(
        select(ranked.c.product_id, ranked.c.unit_price, ranked.c.unit, ranked.c.purchased_at).where(ranked.c.rn == 1)
    ).all()
    return {
        r.product_id: {"price": _safe_float(r.unit_price), "unit": r.unit, "at": r.purchased_at}
        for r in rows
    }


def _load_bom_map(db: Session, product_ids: List[int]) -> Dict[int, List[Dict]]:
    """Tải hàng loạt định lượng BOM đang hoạt động theo danh sách finished_product_id."""
    if not product_ids:
        return {}
    rows = (
        db.query(BillOfMaterial, Product.product_name, Product.default_unit)
        .join(Product, Product.product_id == BillOfMaterial.material_product_id)
        .filter(
            BillOfMaterial.finished_product_id.in_(product_ids),
            BillOfMaterial.is_active == True,  # noqa: E712
        )
        .order_by(BillOfMaterial.bom_id.asc())
        .all()
    )
    bom_map: Dict[int, List[Dict]] = {}
    for bom, mat_name, mat_unit in rows:
        bom_map.setdefault(bom.finished_product_id, []).append({
            "bom_id": bom.bom_id,
            "material_product_id": bom.material_product_id,
            "material_name": mat_name or f"SP #{bom.material_product_id}",
            "quantity_per_unit": _safe_float(bom.quantity_per_unit),
            "unit": bom.unit or mat_unit,
        })
    return bom_map


def _attach_producible(inv_repo: InventoryStockRepository, products: List[Product],
                       bom_map: Dict[int, List[Dict]]) -> Dict[int, Dict]:
    """
    Dự báo số phần làm được của món bán (thành phẩm có BOM) từ tồn nguyên liệu:
    min(floor(tồn nguyên liệu / định lượng 1 phần)) — cùng cách tính với BomService.list_boms (app mobile).
    Gắn thêm `material_stock` vào từng dòng BOM. 1 truy vấn tồn kho cho cả trang.
    """
    from decimal import Decimal

    owner = {p.product_id: p.user_id for p in products}
    keys = sorted({
        (owner[fid], line["material_product_id"])
        for fid, lines in bom_map.items() if fid in owner
        for line in lines
    })
    stock_map = inv_repo.get_latest_stocks_batch(keys) if keys else {}

    result: Dict[int, Dict] = {}
    for fid, lines in bom_map.items():
        if fid not in owner or not lines:
            continue
        best: Optional[int] = None
        limiting: Optional[str] = None
        for line in lines:
            mat_stock = max(Decimal(str(stock_map.get((owner[fid], line["material_product_id"]), 0) or 0)), Decimal("0"))
            line["material_stock"] = float(mat_stock)
            qpu = Decimal(str(line["quantity_per_unit"] or 0))
            can_make = int(mat_stock // qpu) if qpu > 0 else 0
            if best is None or can_make < best:
                best, limiting = can_make, line["material_name"]
        result[fid] = {"quantity": best or 0, "limiting_material": limiting}
    return result


def _serialize_product_item(
    p: Product,
    stock_quantity: float = 0.0,
    user: Optional[User] = None,
    bom_items: Optional[List[Dict]] = None,
    purchase: Optional[Dict] = None,
    producible: Optional[Dict] = None,
) -> Dict:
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
        "purchase_price": purchase["price"] if purchase else None,
        "purchase_unit": purchase["unit"] if purchase else None,
        "purchase_at": purchase["at"] if purchase else None,
        "min_quantity": _safe_float(p.min_quantity),
        "is_active": p.is_active,
        "stock_quantity": stock_quantity,
        "bom_items": bom_items or [],
        # Món bán có BOM: số phần làm được từ tồn nguyên liệu (None = không có BOM)
        "producible_quantity": producible["quantity"] if producible else None,
        "limiting_material": producible["limiting_material"] if producible else None,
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
