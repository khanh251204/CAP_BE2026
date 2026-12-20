from app.repositories.notification_repository import (
    NotificationRepository
)


# Thông báo về thao tác chính người dùng vừa làm (họ đang mở app nên đã thấy kết quả):
# chỉ lưu vào danh sách trong app, không đẩy push FCM.
IN_APP_ONLY_TYPES = {
    "TRANSACTION_PENDING",
    "TRANSACTION_FAILED",
    "TRANSACTION_ERROR",
    "NEW_PRODUCT",
    "REGISTER",
    "AI_SUBSCRIPTION_SUCCESS",
}


class NotificationService:

    @staticmethod
    def get_all_notifications(
        user_id: str
    ):
        return NotificationRepository.get_all(
            user_id
        )

    @staticmethod
    def create_notification(
        data: dict
    ):
        notif = NotificationRepository.create(
            data
        )
        # Tự động đẩy Push Notification qua FCM tới điện thoại của User
        # (gửi "ALL" — thông báo hệ thống / bảo trì — thì đẩy tới mọi thiết bị đã đăng ký)
        try:
            target_user = data.get("userId")
            notif_type = str(data.get("notificationType") or "").upper()
            if target_user and notif_type not in IN_APP_ONLY_TYPES:
                from app.services.fcm_service import FCMService
                title = data.get("title", "VoiceCashBook")
                body = data.get("description", "")
                push_data = {
                    "notificationId": str(notif.get("id", "")),
                    "notificationType": str(data.get("notificationType", "SYSTEM")),
                }
                if str(target_user).upper() == "ALL":
                    FCMService.send_push_to_all(title=title, body=body, data=push_data)
                else:
                    FCMService.send_push_to_user(user_id=target_user, title=title, body=body, data=push_data)
        except Exception:
            pass

        return notif

    @staticmethod
    def mark_as_read(
        notification_id: str,
        user_id: str
    ):
        return NotificationRepository.mark_as_read(
            notification_id,
            user_id
        )

    @staticmethod
    def delete_notification(
        notification_id: str,
        user_id: str
    ):
        return NotificationRepository.delete_for_user(
            notification_id,
            user_id
        )

    @staticmethod
    def delete_all_notifications(
        user_id: str
    ):
        return NotificationRepository.delete_all_for_user(
            user_id
        )
