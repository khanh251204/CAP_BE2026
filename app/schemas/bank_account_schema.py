import re
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class BankAccountRequest(BaseModel):
    bank_bin: str = Field(..., description="Mã ngân hàng Napas 6 số, vd 970436")
    bank_name: str = Field(..., max_length=50, description="Tên ngắn của ngân hàng")
    account_number: str = Field(..., description="Số tài khoản nhận tiền")
    account_holder: str = Field(..., max_length=100, description="Tên chủ tài khoản")

    @field_validator("bank_bin")
    @classmethod
    def _bin(cls, v: str) -> str:
        if not re.fullmatch(r"[0-9]{6}", v.strip()):
            raise ValueError("Ngân hàng không hợp lệ")
        return v.strip()

    @field_validator("account_number")
    @classmethod
    def _number(cls, v: str) -> str:
        # Bỏ dấu cách, dấu chấm khi người dùng chép "0123 456 789"
        clean = re.sub(r"[\s.\-]", "", v)
        if not re.fullmatch(r"[0-9A-Za-z]{4,19}", clean):
            raise ValueError("Số tài khoản phải có 4 đến 19 chữ số hoặc chữ cái không dấu")
        return clean

    @field_validator("bank_name", "account_holder")
    @classmethod
    def _text(cls, v: str) -> str:
        clean = " ".join(v.split())
        if not clean:
            raise ValueError("Không được để trống")
        return clean


class BankAccountResponse(BaseModel):
    bank_bin: str
    bank_name: str
    account_number: str
    account_holder: str
    account_id: Optional[int] = Field(None, description="Sổ quỹ ngân hàng (Account) để ghi tiền chuyển khoản")


class BankAccountEnvelope(BaseModel):
    bank_account: Optional[BankAccountResponse] = Field(None, description="null khi chưa cài tài khoản nhận tiền")
