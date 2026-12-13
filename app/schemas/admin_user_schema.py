from datetime import datetime, timezone
from typing import Optional, List
from pydantic import BaseModel, Field, field_serializer


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """
    Các mốc khóa / mở khóa được ghi bằng datetime.utcnow() (naive UTC).
    Gắn tzinfo=UTC để JSON có hậu tố "Z"/"+00:00" → trình duyệt tự đổi đúng sang giờ địa phương,
    tránh lệch 7 tiếng khi hiển thị (giờ UTC bị hiểu nhầm là giờ Việt Nam).
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


class AdminUserPagination(BaseModel):
    page: int = Field(..., description="Trang hiện tại (1-based)")
    limit: int = Field(..., description="Số bản ghi trên mỗi trang")
    total: int = Field(..., description="Tổng số bản ghi thỏa mãn điều kiện lọc")
    total_pages: int = Field(..., description="Tổng số trang")


class AdminUserListItem(BaseModel):
    id: int = Field(..., description="ID người dùng")
    user_id: int = Field(..., description="ID người dùng (alias)")
    full_name: str = Field(..., description="Họ và tên")
    email: str = Field(..., description="Email đăng nhập")
    phone_number: Optional[str] = Field(None, description="Số điện thoại")
    role: str = Field(..., description="Vai trò: admin, user, owner, staff")
    status: str = Field(..., description="Trạng thái tài khoản: ACTIVE, LOCKED, UNVERIFIED")
    business_type: Optional[str] = Field(None, description="Loại hình kinh doanh: RESELLER, PRODUCER, SERVICE")
    account_type: Optional[str] = Field("personal", description="Loại tài khoản: personal, business")
    store_name: Optional[str] = Field(None, description="Tên cửa hàng")
    region: Optional[str] = Field(None, description="Vùng miền / Tỉnh thành")
    is_verified: bool = Field(False, description="Trạng thái xác thực email")
    lock_until: Optional[datetime] = Field(None, description="Thời điểm hết hạn khóa tài khoản")
    created_at: datetime = Field(..., description="Thời gian tạo tài khoản")

    @field_serializer("lock_until")
    def _serialize_lock_until(self, value: Optional[datetime]) -> Optional[datetime]:
        return _as_utc(value)


class AdminUserSummaryResponse(BaseModel):
    total: int = Field(0, description="Tổng số tài khoản trong hệ thống")
    active: int = Field(0, description="Số tài khoản đang hoạt động")
    locked: int = Field(0, description="Số tài khoản đang bị khóa")
    unverified: int = Field(0, description="Số tài khoản chưa xác thực email")


class AdminUserListResponse(BaseModel):
    items: List[AdminUserListItem] = Field(..., description="Danh sách người dùng")
    pagination: AdminUserPagination = Field(..., description="Thông tin phân trang")


class AdminUserDetailResponse(BaseModel):
    id: int = Field(..., description="ID người dùng")
    user_id: int = Field(..., description="ID người dùng (alias)")
    full_name: str = Field(..., description="Họ và tên")
    email: str = Field(..., description="Email đăng nhập")
    phone_number: Optional[str] = Field(None, description="Số điện thoại")
    role: str = Field(..., description="Vai trò: admin, user, owner, staff")
    status: str = Field(..., description="Trạng thái tài khoản: ACTIVE, LOCKED, UNVERIFIED")
    business_type: Optional[str] = Field(None, description="Loại hình kinh doanh: RESELLER, PRODUCER, SERVICE")
    account_type: Optional[str] = Field("personal", description="Loại tài khoản: personal, business")
    store_name: Optional[str] = Field(None, description="Tên cửa hàng")
    region: Optional[str] = Field(None, description="Vùng miền / Tỉnh thành")
    province_code: Optional[str] = Field(None, description="Mã tỉnh/thành")
    ward_code: Optional[str] = Field(None, description="Mã phường/xã")
    ward_name: Optional[str] = Field(None, description="Tên phường/xã")
    address_detail: Optional[str] = Field(None, description="Địa chỉ chi tiết")
    is_verified: bool = Field(False, description="Trạng thái xác thực email")
    failed_attempts: Optional[int] = Field(0, description="Số lần đăng nhập thất bại")
    lock_until: Optional[datetime] = Field(None, description="Thời điểm hết hạn khóa tài khoản")
    # Lần khóa gần nhất (chỉ có khi tài khoản đang bị khóa)
    lock_reason_code: Optional[str] = Field(None, description="Mã lý do khóa: TOO_MANY_FAILED_LOGINS, ADMIN_LOCK")
    lock_reason: Optional[str] = Field(None, description="Lý do khóa")
    locked_at: Optional[datetime] = Field(None, description="Thời điểm bị khóa")
    locked_by_name: Optional[str] = Field(None, description="Admin đã khóa (trống = hệ thống tự khóa)")
    created_at: datetime = Field(..., description="Thời gian tạo tài khoản")

    @field_serializer("lock_until", "locked_at")
    def _serialize_lock_times(self, value: Optional[datetime]) -> Optional[datetime]:
        return _as_utc(value)


class AdminUserStatusUpdateRequest(BaseModel):
    status: str = Field(..., description="Trạng thái mới: LOCKED, ACTIVE, UNLOCKED")
    reason: Optional[str] = Field(None, description="Lý do khóa / mở khóa tài khoản")


class AdminUserStatusUpdateResponse(BaseModel):
    success: bool = Field(True, description="Thao tác thành công")
    message: str = Field(..., description="Thông điệp phản hồi")
    user_id: int = Field(..., description="ID người dùng được cập nhật")
    status: str = Field(..., description="Trạng thái sau khi cập nhật")
    lock_until: Optional[datetime] = Field(None, description="Thời điểm hết hạn khóa tài khoản (nếu có)")

    @field_serializer("lock_until")
    def _serialize_lock_until(self, value: Optional[datetime]) -> Optional[datetime]:
        return _as_utc(value)


class AdminUserLockHistoryItem(BaseModel):
    id: int
    action: str = Field(..., description="LOCK | UNLOCK")
    reason_code: str = Field(..., description="TOO_MANY_FAILED_LOGINS | ADMIN_LOCK | EMAIL_OTP_UNLOCK | ADMIN_UNLOCK")
    reason_label: str = Field(..., description="Mô tả lý do bằng tiếng Việt")
    reason: Optional[str] = Field(None, description="Lý do chi tiết (admin nhập hoặc hệ thống ghi)")
    actor_id: Optional[int] = Field(None, description="Admin thực hiện (trống = hệ thống / người dùng)")
    actor_name: Optional[str] = Field(None, description="Tên người thực hiện")
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> datetime:
        return _as_utc(value)


class AdminUserLockHistoryResponse(BaseModel):
    user_id: int
    items: List[AdminUserLockHistoryItem]
