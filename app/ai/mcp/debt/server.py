from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from sqlalchemy.orm import Session

from app.configs.database import get_db_session
from app.controllers.debt_controller import DebtController
from app.services.new_customer_service import NEW_CUSTOMER_KEY, resolve_customer_id
from app.services.new_supplier_service import NEW_SUPPLIER_KEY, resolve_supplier_id
from app.ai.mcp.debt.tools import (
    GhiNoKhachHangInput,
    GhiNoKhachHangOutput,
    ThuNoKhachHangInput,
    ThuNoKhachHangOutput,
    GhiNoNhaCungCapInput,
    GhiNoNhaCungCapOutput,
    ThuNoNhaCungCapInput,
    ThuNoNhaCungCapOutput,
)
from app.utils.spoken_date import parse_spoken_date

mcp = FastMCP("debt")
server = mcp  # alias for client.py MCP_SERVERS consistency


@mcp.tool()
def ghi_no_khach_hang(input: GhiNoKhachHangInput, user_id: int) -> GhiNoKhachHangOutput:
    """
    Ghi nhận khoản nợ phải thu (receivable) mới cho một khách hàng.
    Dùng khi khách mua hàng nhưng chưa trả đủ tiền.
    """
    db: Session = get_db_session()
    try:
        # Khách hàng mới (nếu có) chỉ được flush; create_customer_debt commit/rollback chung một session
        customer_id = resolve_customer_id(db, user_id, {
            "customer_id": input.customer_id,
            "customer_name": input.customer_name,
            NEW_CUSTOMER_KEY: input.new_customer,
        })
        if not customer_id:
            db.rollback()
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy khách hàng '{input.customer_name or ''}' trong hệ thống.",
            )
        result = DebtController.create_customer_debt(
            db=db,
            user_id=user_id,
            customer_id=customer_id,
            total_debt=input.original_amount,
            transaction_id=input.transaction_id,
            note=input.note,
            input_method=getattr(input, "input_method", "MANUAL"),
        )
        return GhiNoKhachHangOutput(**result)
    finally:
        db.close()


@mcp.tool()
def thu_no_khach_hang(input: ThuNoKhachHangInput, user_id: int) -> ThuNoKhachHangOutput:
    """
    Ghi nhận việc thu tiền từ khách hàng đang có nợ.
    - Nếu input.debt_id có giá trị: thu đích danh 1 khoản nợ.
    - Nếu input.customer_id có giá trị: thu tổng, tự động phân bổ FIFO
      qua các khoản nợ đang mở của khách hàng đó (khoản cũ nhất trả trước).
    """
    db: Session = get_db_session()
    try:
        result = DebtController.collect_customer_debt(
            db=db,
            user_id=user_id,
            account_id=input.account_id,
            amount=input.amount,
            debt_id=input.debt_id,
            customer_id=input.customer_id,
            note=input.note,
            input_method=getattr(input, "input_method", "MANUAL"),
        )
        return ThuNoKhachHangOutput(**result)
    finally:
        db.close()


@mcp.tool()
def ghi_no_nha_cung_cap(input: GhiNoNhaCungCapInput, user_id: int) -> GhiNoNhaCungCapOutput:
    """
    Ghi nhận khoản nợ phải trả (payable) mới cho nhà cung cấp.
    Dùng khi nhập hàng nhưng chưa trả đủ tiền.
    """
    db: Session = get_db_session()
    try:
        # Nhà cung cấp mới (nếu có) chỉ được flush; create_supplier_debt commit/rollback chung một session
        supplier_id = resolve_supplier_id(db, user_id, {
            "supplier_id": input.supplier_id,
            "supplier_name": input.supplier_name,
            NEW_SUPPLIER_KEY: input.new_supplier,
        })
        if not supplier_id:
            db.rollback()
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy nhà cung cấp '{input.supplier_name or ''}' trong hệ thống.",
            )
        result = DebtController.create_supplier_debt(
            db=db,
            user_id=user_id,
            supplier_id=supplier_id,
            total_debt=input.original_amount,
            transaction_id=input.transaction_id,
            note=input.note,
            input_method=getattr(input, "input_method", "MANUAL"),
            transaction_date=parse_spoken_date(input.date),
        )
        return GhiNoNhaCungCapOutput(**result)
    finally:
        db.close()


@mcp.tool()
def thu_no_nha_cung_cap(input: ThuNoNhaCungCapInput, user_id: int) -> ThuNoNhaCungCapOutput:
    """
    Ghi nhận việc trả tiền nợ cho nhà cung cấp đang có nợ phải trả (PAYABLE).
    - Nếu input.debt_id có giá trị: trả đích danh 1 khoản nợ.
    - Nếu input.supplier_id có giá trị: trả tổng, tự động phân bổ FIFO
      qua các khoản nợ đang mở của nhà cung cấp đó (khoản cũ nhất trả trước).
    """
    db: Session = get_db_session()
    try:
        result = DebtController.pay_supplier_debt(
            db=db,
            user_id=user_id,
            account_id=input.account_id,
            amount=input.amount,
            debt_id=input.debt_id,
            supplier_id=input.supplier_id,
            note=input.note,
            input_method=getattr(input, "input_method", "MANUAL"),
        )
        return ThuNoNhaCungCapOutput(**result)
    finally:
        db.close()



if __name__ == "__main__":
    server.run(
        transport="streamable-http"
    )
