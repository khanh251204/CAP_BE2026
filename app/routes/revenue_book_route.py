from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_permission
from app.routes.report_route import extract_period_params
from app.services.reports.revenue_book import RevenueBook
from app.services.reports.revenue_book_xlsx import build_xlsx

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

revenue_book_router = APIRouter(
    prefix="/reports/revenue-book", tags=["Revenue Book"], dependencies=[Depends(require_permission("report:read"))],
)


class BookOwner(BaseModel):
    """Thông tin in ở đầu sổ. Chỉ dùng để tạo file, không lưu lại (mã số thuế có thể là số căn cước)."""
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field("", max_length=255)
    address: str = Field("", max_length=500)
    tax_code: str = Field("", max_length=20, pattern=r"^[0-9-]*$")
    place: str = Field("", max_length=500)


@revenue_book_router.get("", summary="Sổ doanh thu mẫu S1a-HKD theo tháng, quý, năm")
def get_revenue_book(
    group: Literal["day", "sale"] = Query("day", description="day: mỗi ngày một dòng; sale: mỗi đơn một dòng"),
    params: dict = Depends(extract_period_params),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    return RevenueBook.build(db, user_id, params, group)


@revenue_book_router.post("/xlsx", summary="Xuất sổ doanh thu ra Excel", response_class=Response)
def export_xlsx(
    owner: BookOwner,
    group: Literal["day", "sale"] = Query("day"),
    params: dict = Depends(extract_period_params),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    data = build_xlsx(RevenueBook.build(db, user_id, params, group), owner.model_dump())
    return Response(data, media_type=XLSX, headers={"Content-Disposition": 'attachment; filename="so-doanh-thu.xlsx"'})
