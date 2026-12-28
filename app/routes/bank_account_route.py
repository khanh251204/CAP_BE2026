from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_store_owner
from app.schemas.bank_account_schema import BankAccountEnvelope, BankAccountRequest
from app.services.bank_account_service import BankAccountService

# Dữ liệu của chính người đăng nhập, không nhận user_id từ client
bank_account_router = APIRouter(prefix="/users/me/bank-account", tags=["Receiving Bank Account"])


@bank_account_router.get("", response_model=BankAccountEnvelope, summary="Tài khoản nhận tiền qua QR")
def get_bank_account(db: Session = Depends(get_db), user_id: int = Depends(get_current_user_id)):
    return {"bank_account": BankAccountService.get(db, user_id)}


@bank_account_router.put("", response_model=BankAccountEnvelope, summary="Lưu tài khoản nhận tiền qua QR")
def save_bank_account(
    request: BankAccountRequest,
    db: Session = Depends(get_db),
    user_id: int = Depends(require_store_owner),
):
    return {"bank_account": BankAccountService.save(db, user_id, request)}


@bank_account_router.delete("", status_code=status.HTTP_204_NO_CONTENT, summary="Gỡ tài khoản nhận tiền")
def delete_bank_account(db: Session = Depends(get_db), user_id: int = Depends(require_store_owner)):
    BankAccountService.delete(db, user_id)
