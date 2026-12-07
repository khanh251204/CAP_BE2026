from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from typing import Optional

from app.controllers.notification_controller import NotificationController
from app.configs.jwt import authenticate_user

router = APIRouter()


# GET
@router.get("/notifications")
def get_notifications(
    payload: dict = Depends(authenticate_user)
):
    user_id = payload.get("sub")

    return NotificationController.get_all_notifications(
        user_id=str(user_id)
    )


# MARK AS READ
class NotificationUpdateSchema(BaseModel):
    is_read: bool


@router.patch(
    "/notifications/{notification_id}"
)
def mark_notification_as_read(
    notification_id: str,
    data: NotificationUpdateSchema,
    payload: dict = Depends(authenticate_user)
):
    """Cập nhật một phần thông báo. Hiện chỉ hỗ trợ đánh dấu đã đọc: {"is_read": true}."""
    if not data.is_read:
        raise HTTPException(status_code=422, detail="Chỉ hỗ trợ đánh dấu đã đọc (is_read = true)")
    user_id = payload.get("sub")

    return NotificationController.mark_as_read(
        notification_id,
        str(user_id)
    )


class FCMTokenRegisterSchema(BaseModel):
    fcmToken: str
    deviceType: Optional[str] = "mobile"


# REGISTER FCM TOKEN
@router.post("/users/me/devices", status_code=201)
def register_fcm_token(
    data: FCMTokenRegisterSchema,
    payload: dict = Depends(authenticate_user)
):
    user_id = payload.get("sub")
    from app.services.fcm_service import FCMService
    success = FCMService.register_device_token(
        user_id=str(user_id),
        fcm_token=data.fcmToken,
        device_type=data.deviceType
    )
    return {
        "success": success,
        "message": "Đã lưu FCM device token thành công" if success else "Lưu token thất bại"
    }

class FCMTokenUnregisterSchema(BaseModel):
    fcmToken: str


# UNREGISTER FCM TOKEN (gọi trước khi đăng xuất: máy này thôi nhận push của tài khoản)
@router.post("/users/me/devices/unregister")
def unregister_fcm_token(
    data: FCMTokenUnregisterSchema,
    payload: dict = Depends(authenticate_user)
):
    from app.services.fcm_service import FCMService
    success = FCMService.unregister_device_token(
        user_id=str(payload.get("sub")),
        fcm_token=data.fcmToken
    )
    return {"success": success}


# DELETE ALL (của user hiện tại)
@router.delete("/notifications")
def delete_all_notifications(
    payload: dict = Depends(authenticate_user)
):
    user_id = payload.get("sub")

    return NotificationController.delete_all_notifications(
        str(user_id)
    )


# DELETE ONE
@router.delete("/notifications/{notification_id}")
def delete_notification(
    notification_id: str,
    payload: dict = Depends(authenticate_user)
):
    user_id = payload.get("sub")

    return NotificationController.delete_notification(
        notification_id,
        str(user_id)
    )
