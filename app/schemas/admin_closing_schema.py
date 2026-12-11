"""
Admin Closing Management — Pydantic Schemas

Admin xem / quản lý chốt sổ của toàn bộ người dùng.
Không trả password_hash, token hay dữ liệu nhạy cảm của User.
"""
from decimal import Decimal
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.closing_schema import ClosingReportResponse, ClosingSettingResponse


class AdminPagination(BaseModel):
    page: int
    limit: int
    total: int
    total_pages: int


class AdminClosingUserBrief(BaseModel):
    """Thông tin chủ sổ an toàn cho Admin xem."""
    user_id: int
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone_number: Optional[str] = None
    business_type: Optional[str] = None
    store_name: Optional[str] = None


# ========================================
# Overview
# ========================================

class AdminClosingOverviewResponse(BaseModel):
    total_periods: int = 0
    by_status: Dict[str, int] = Field(default_factory=dict, description="CLOSED / OPEN / REOPENED")
    by_period_type: Dict[str, int] = Field(default_factory=dict, description="DAY / MONTH / QUARTER / YEAR")
    users_with_closings: int = 0
    closed_last_7_days: int = 0
    open_periods: int = Field(0, description="Số kỳ đang mở lại, chưa chốt lại")
    reports_by_status: Dict[str, int] = Field(default_factory=dict, description="PENDING / SENT / FAILED")
    settings_total: int = 0
    auto_close_enabled: int = Field(0, description="Số user đang bật tự động chốt sổ")
    settings_inactive: int = 0


# ========================================
# Closing periods
# ========================================

class AdminClosingPeriodItem(BaseModel):
    closing_id: int
    user_id: int
    user: Optional[AdminClosingUserBrief] = None
    period_type: str
    period_start: str
    period_end: str
    total_sales: Decimal
    total_purchase: Decimal
    total_income: Decimal
    total_expense: Decimal
    total_receivable: Decimal
    total_payable: Decimal
    total_inventory_value: Optional[Decimal] = Decimal("0.00")
    # Có trong email chốt sổ, lưu lúc chốt. null: kỳ chốt trước khi lưu 3 số này
    cogs: Optional[Decimal] = None
    operating_expense: Optional[Decimal] = None
    profit: Optional[Decimal] = None
    status: str
    note: Optional[str] = None
    closed_at: Optional[str] = None
    created_at: Optional[str] = None
    transaction_count: int = 0
    failed_report_count: int = 0


class AdminClosingPeriodListResponse(BaseModel):
    items: List[AdminClosingPeriodItem] = Field(default_factory=list)
    pagination: AdminPagination


class AdminClosingPeriodDetailResponse(AdminClosingPeriodItem):
    reports: List[ClosingReportResponse] = Field(default_factory=list)


class AdminClosingReopenRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500, description="Lý do mở lại kỳ chốt (bắt buộc với Admin)")
    notify_user: bool = Field(True, description="Gửi thông báo cho chủ sổ")


class AdminClosingRecloseRequest(BaseModel):
    note: Optional[str] = Field(None, max_length=500, description="Ghi chú khi chốt lại kỳ")


class AdminClosingStatusUpdateRequest(BaseModel):
    """
    PATCH /admin/closing/periods/{id}: đổi trạng thái kỳ chốt.
    - status = "OPEN"   : mở lại kỳ đã chốt (bắt buộc reason, có thể kèm notify_user)
    - status = "CLOSED" : chốt lại kỳ đang mở (có thể kèm note)
    """
    status: Literal["OPEN", "CLOSED"]
    reason: Optional[str] = Field(None, min_length=3, max_length=500, description="Lý do mở lại (bắt buộc khi status = OPEN)")
    notify_user: bool = Field(True, description="Gửi thông báo cho chủ sổ khi mở lại")
    note: Optional[str] = Field(None, max_length=500, description="Ghi chú khi chốt lại")

    @model_validator(mode="after")
    def _require_reason_when_reopen(self):
        if self.status == "OPEN" and not (self.reason and self.reason.strip()):
            raise ValueError("Bắt buộc nhập lý do (reason) khi mở lại kỳ chốt")
        return self


# ========================================
# Closing reports (email log)
# ========================================

class AdminClosingReportItem(ClosingReportResponse):
    user: Optional[AdminClosingUserBrief] = None
    period_type: Optional[str] = None
    period_start: Optional[str] = None
    period_end: Optional[str] = None


class AdminClosingReportListResponse(BaseModel):
    items: List[AdminClosingReportItem] = Field(default_factory=list)
    pagination: AdminPagination


# ========================================
# Closing settings
# ========================================

class AdminClosingSettingItem(ClosingSettingResponse):
    user: Optional[AdminClosingUserBrief] = None
    updated_at: Optional[str] = None


class AdminClosingSettingListResponse(BaseModel):
    items: List[AdminClosingSettingItem] = Field(default_factory=list)
    pagination: AdminPagination


# ========================================
# Daily status (ai đã / chưa chốt sổ một ngày)
# ========================================

class AdminClosingDailySchedule(BaseModel):
    period_type: str
    closing_time: str


class AdminClosingDailyClosing(BaseModel):
    closing_id: int
    period_type: str
    period_start: str
    period_end: str
    status: str
    closed_at: Optional[str] = None


class AdminClosingDailyTotals(BaseModel):
    """Tạm tính từ giao dịch trong ngày, có cả giao dịch chưa chốt."""
    transaction_count: int = 0
    total_amount: Decimal = Decimal("0")
    total_sales: Decimal = Decimal("0")
    total_purchase: Decimal = Decimal("0")
    total_expense: Decimal = Decimal("0")


class AdminClosingDailyItem(AdminClosingDailyTotals):
    user: AdminClosingUserBrief
    closing_status: Literal["CLOSED", "REOPENED", "OPEN", "NOT_CLOSED"]
    closing: Optional[AdminClosingDailyClosing] = None
    auto_close: bool = False
    auto_close_schedules: List[AdminClosingDailySchedule] = Field(default_factory=list)


class AdminClosingDailySummary(AdminClosingDailyTotals):
    total_users: int = 0
    closed_users: int = 0
    not_closed_users: int = 0
    auto_close_users: int = 0
    users_with_transactions: int = 0
    not_closed_with_transactions: int = 0


class AdminClosingDailyStatusResponse(BaseModel):
    date: str
    # Kỳ đang xem: DAY / MONTH / QUARTER / YEAR chứa `date`
    period_type: str = "DAY"
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    summary: AdminClosingDailySummary
    items: List[AdminClosingDailyItem]
    pagination: AdminPagination
