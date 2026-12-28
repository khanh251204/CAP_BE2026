"""
Trang quản trị cho các tính năng riêng của v2 (chỉ đọc):
  /admin/store-members   Nhân viên của các cửa hàng
  /admin/data-consents   Ai đã đồng ý / rút lại việc gửi dữ liệu cho dịch vụ AI
  /admin/invoice-checks  Các lần kiểm hóa đơn XML
  /admin/debts           Công nợ

Dùng lại quyền admin_user:read và admin_transaction:read nên không phải thêm dòng vào bảng Permission.
"""
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import require_admin_area, require_permission
from app.services.admin_debt_service import AdminDebtService
from app.services.admin_shop_service import AdminDataConsentService, AdminInvoiceCheckService, AdminStoreMemberService

router = APIRouter(prefix="/admin", tags=["Admin - Cửa hàng, dữ liệu, hóa đơn, công nợ"],
                   dependencies=[Depends(require_admin_area)])

_users = [Depends(require_permission("admin_user:read"))]
_transactions = [Depends(require_permission("admin_transaction:read"))]

Page = Query(1, ge=1)
Limit = Query(20, ge=1, le=100)
Search = Query(None, max_length=100)
Direction = Optional[Literal["RECEIVABLE", "PAYABLE"]]
DebtStatus = Optional[Literal["OPEN", "UNPAID", "PARTIAL", "PAID"]]


@router.get("/store-members", dependencies=_users, summary="Nhân viên của các cửa hàng")
def list_store_members(page: int = Page, limit: int = Limit, search: Optional[str] = Search,
                       status: Optional[Literal["ACTIVE", "PENDING"]] = None, db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminStoreMemberService.list(db, page, limit, search, status)


@router.get("/store-members/summary", dependencies=_users, summary="Số cửa hàng có nhân viên, số cửa hàng đã cài QR")
def store_member_summary(db: Session = Depends(get_db)) -> Dict[str, int]:
    return AdminStoreMemberService.summary(db)


@router.get("/data-consents", dependencies=_users, summary="Trạng thái đồng ý dữ liệu của từng người")
def list_data_consents(page: int = Page, limit: int = Limit, search: Optional[str] = Search,
                       status: Optional[Literal["GRANTED", "OUTDATED", "REVOKED", "NONE"]] = None,
                       db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminDataConsentService.list(db, page, limit, search, status)


@router.get("/data-consents/summary", dependencies=_users, summary="Đếm người dùng theo trạng thái đồng ý")
def data_consent_summary(db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminDataConsentService.summary(db)


@router.get("/data-consents/{user_id}/history", dependencies=_users, summary="Mọi lần đồng ý / rút lại của một người")
def data_consent_history(user_id: int = Path(ge=1), db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    return AdminDataConsentService.history(db, user_id)


@router.get("/invoice-checks", dependencies=_transactions, summary="Các lần kiểm hóa đơn XML")
def list_invoice_checks(page: int = Page, limit: int = Limit, search: Optional[str] = Search,
                        level: Optional[Literal["ok", "review", "serious"]] = None,
                        db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminInvoiceCheckService.list(db, page, limit, search, level)


@router.get("/invoice-checks/summary", dependencies=_transactions, summary="Số hóa đơn theo mức và mã số thuế bị báo nhiều")
def invoice_check_summary(db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminInvoiceCheckService.summary(db)


@router.get("/debts", dependencies=_transactions, summary="Công nợ của mọi cửa hàng")
def list_debts(page: int = Page, limit: int = Limit, search: Optional[str] = Search, direction: Direction = None,
               status: DebtStatus = None, db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminDebtService.list(db, page, limit, search=search, direction=direction, status=status)


@router.get("/debts/summary", dependencies=_transactions, summary="Tổng còn phải thu, còn phải trả theo bộ lọc")
def debt_summary(search: Optional[str] = Search, direction: Direction = None, status: DebtStatus = None,
                 db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminDebtService.summary(db, search=search, direction=direction, status=status)


@router.get("/debts/{debt_id}", dependencies=_transactions, summary="Một khoản nợ và các lần trả")
def debt_detail(debt_id: int = Path(ge=1), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return AdminDebtService.detail(db, debt_id)
