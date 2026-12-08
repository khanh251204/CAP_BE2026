from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field, ConfigDict, model_validator

from app.services.input_safety import reject_markup as _reject_markup  # chặn thẻ HTML / script


# REGISTER
class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fullName: str = Field(min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    accountType: Literal["personal", "business"]
    province: str = Field(min_length=2, max_length=100)
    storeName: Optional[str] = Field(default=None, max_length=255)
    businessField: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def validate_fields(self):
        if not self.fullName or not self.fullName.strip():
            raise ValueError("Họ và tên không được để trống hoặc chỉ chứa khoảng trắng")
        self.fullName = self.fullName.strip()
        if len(self.fullName) < 2:
            raise ValueError("Họ và tên phải có ít nhất 2 ký tự")
        self.province = self.province.strip()
        if len(self.province) < 2:
            raise ValueError("Tỉnh/thành phố phải có ít nhất 2 ký tự")
        if len(str(self.email).split("@")[0]) > 64:
            raise ValueError("Phần trước @ của email tối đa 64 ký tự")
        _reject_markup(self.fullName, "Họ và tên")
        _reject_markup(self.province, "Tỉnh / thành phố")
        _reject_markup(self.storeName, "Tên cửa hàng")
        _reject_markup(self.businessField, "Lĩnh vực kinh doanh")
        _reject_markup(self.password, "Mật khẩu", strict=False)

        if self.accountType == "business":
            if not self.storeName or not self.storeName.strip():
                raise ValueError("Tên cửa hàng/doanh nghiệp là bắt buộc")
            if not self.businessField or not self.businessField.strip():
                raise ValueError("Lĩnh vực kinh doanh là bắt buộc")

        self.businessField = (self.businessField or "").strip() or None
        if self.businessField:
            allowed_types = {"RESELLER", "PRODUCER", "SERVICE"}
            clean_type = self.businessField.strip().upper()
            if clean_type not in allowed_types:
                raise ValueError(
                    "Lĩnh vực kinh doanh chỉ chấp nhận một trong các giá trị: RESELLER, PRODUCER, SERVICE"
                )
            self.businessField = clean_type

        return self


# LOGIN
class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def no_markup(self):
        _reject_markup(self.password, "Mật khẩu", strict=False)
        return self


# SEND OTP
class SendOTPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    purpose: Literal["verify_email", "forgot_password", "unlock_account"]


# VERIFY OTP
class VerifyOTPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    purpose: Literal["verify_email", "forgot_password", "unlock_account"]


class VerifyForgotOTPRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


# RESET PASSWORD / FORGOT PASSWORD
class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    resetToken: Optional[str] = Field(default=None, alias="reset_token")
    token: Optional[str] = None
    email: Optional[EmailStr] = None
    otp: Optional[str] = Field(default=None, alias="code")
    newPassword: Optional[str] = Field(default=None, alias="new_password")
    password: Optional[str] = None

    @model_validator(mode="after")
    def resolve_fields(self):
        effective_token = self.resetToken or self.token
        if effective_token:
            clean_token = effective_token.strip()
            if clean_token.lower() not in ("cookie", "undefined", "null"):
                self.resetToken = clean_token
            else:
                self.resetToken = None

        if self.email:
            self.email = self.email.strip().lower()

        if self.otp:
            self.otp = str(self.otp).strip()

        effective_password = self.newPassword or self.password
        if not effective_password:
            raise ValueError("Mật khẩu mới là bắt buộc")
        if len(effective_password) < 8 or len(effective_password) > 128:
            raise ValueError("Mật khẩu phải có từ 8 đến 128 ký tự")
        _reject_markup(effective_password, "Mật khẩu", strict=False)
        self.newPassword = effective_password
        return self


# FORGOT PASSWORD (ALIAS)
ForgotPasswordRequest = ResetPasswordRequest


# CHANGE PASSWORD
class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    oldPassword: Optional[str] = Field(default=None, alias="old_password")
    currentPassword: Optional[str] = Field(default=None, alias="current_password")
    newPassword: Optional[str] = Field(default=None, alias="new_password")
    password: Optional[str] = None
    confirmPassword: Optional[str] = Field(default=None, alias="confirm_password")

    @model_validator(mode="after")
    def validate_fields(self):
        old_pwd = self.oldPassword or self.currentPassword
        if old_pwd:
            self.oldPassword = old_pwd

        new_pwd = self.newPassword or self.password
        if not new_pwd:
            raise ValueError("Mật khẩu mới là bắt buộc")
        if len(new_pwd) < 8 or len(new_pwd) > 128:
            raise ValueError("Mật khẩu mới phải từ 8 đến 128 ký tự")
        _reject_markup(new_pwd, "Mật khẩu mới", strict=False)
        self.newPassword = new_pwd

        if self.confirmPassword is not None and self.confirmPassword != self.newPassword:
            raise ValueError("Mật khẩu xác nhận không khớp")

        return self


# GOOGLE
class GoogleLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idToken: str = Field(min_length=1)
