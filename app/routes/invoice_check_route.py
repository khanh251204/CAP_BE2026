from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_permission
from app.services.invoice.invoice_check_service import InvoiceCheckService
from app.services.invoice.xml_invoice import MAX_BYTES, InvalidInvoiceError

invoice_check_router = APIRouter(
    prefix="/invoices/xml-checks", tags=["Invoice XML Check"],
    dependencies=[Depends(require_permission("transaction:purchase"))],
)


@invoice_check_router.post("", summary="Kiểm tra một file XML hóa đơn điện tử")
def check_invoice(
    file: UploadFile = File(..., description="File XML hóa đơn gốc"),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    """level: ok (không thấy điểm bất thường) | review (cần xem lại) | serious (dấu hiệu bị sửa). Không gọi AI, không lưu file gốc."""
    try:
        return InvoiceCheckService.check(db, user_id, file.file.read(MAX_BYTES + 1))
    except InvalidInvoiceError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))


@invoice_check_router.get("", summary="Các hóa đơn đã kiểm tra")
def list_checks(
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    return {"items": InvoiceCheckService.history(db, user_id, limit)}


@invoice_check_router.delete("/{check_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Xóa khỏi danh sách đã kiểm")
def delete_check(check_id: int, db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    InvoiceCheckService.delete(db, user_id, check_id)
