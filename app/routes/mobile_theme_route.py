from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_admin_area, require_permission
from app.schemas.mobile_theme_schema import (
    AdminMobileThemeResponse,
    MobileThemeConfigResponse,
    MobileThemeUpdateRequest,
)
from app.services import mobile_theme_service
from app.services.system_log_service import log_event

# Công khai: app cần theme ngay ở màn Đăng nhập. Không chứa dữ liệu người dùng.
mobile_theme_router = APIRouter(prefix="/mobile-themes", tags=["Mobile Theme"])

router = APIRouter(
    prefix="/admin/mobile-themes",
    tags=["Admin - Mobile Theme"],
    dependencies=[Depends(require_admin_area), Depends(require_permission("system:setting_manage"))],
)


@mobile_theme_router.get(
    "",
    response_model=MobileThemeConfigResponse,
    summary="Theme mà app mobile được dùng",
)
def get_mobile_theme_config(db: Session = Depends(get_db)):
    return {"success": True, "data": mobile_theme_service.get_config(db)}


@router.get("", response_model=AdminMobileThemeResponse, summary="Admin xem cấu hình theme của app mobile")
def get_admin_mobile_themes(db: Session = Depends(get_db)):
    return {"success": True, "data": mobile_theme_service.read_admin(db)}


@router.put(
    "",
    response_model=AdminMobileThemeResponse,
    summary="Admin bật / tắt theme và chọn theme mặc định",
    description="Theme mặc định phải nằm trong danh sách đang bật. Sai thì 422 và không lưu gì.",
)
def update_admin_mobile_themes(
    payload: MobileThemeUpdateRequest,
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    try:
        data = mobile_theme_service.save_config(db, payload.default_theme, payload.enabled_themes, current_user_id)
    except mobile_theme_service.MobileThemeError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    log_event("INFO", "ADMIN", "Admin đổi theme app mobile", detail=payload.model_dump(), user_id=current_user_id)
    return {"success": True, "data": data}
