import logging
import threading
from datetime import datetime
from typing import Optional, Dict, Any, List
from firebase_admin import messaging
from app.configs.firebase import db

logger = logging.getLogger(__name__)


class FCMService:
    """
    Firebase Cloud Messaging (FCM) Service:
    - Gửi Push Notification tới thiết bị người dùng qua FCM Token hoặc Topic.
    - Quản lý token thiết bị trong Firestore collection `user_fcm_tokens`.
    - Tích hợp fallback an toàn (nếu user chưa đăng ký token FCM thì vẫn ghi thông báo in-app).
    """

    @classmethod
    def register_device_token(cls, user_id: str | int, fcm_token: str, device_type: str = "mobile"):
        """Lưu hoặc cập nhật FCM Device Token của User vào Firestore."""
        if not user_id or not fcm_token:
            return False
        str_user_id = str(user_id)
        try:
            # Một máy chỉ thuộc một tài khoản: đổi tài khoản trên cùng máy thì bỏ token của user cũ
            for doc in db.collection("user_fcm_tokens").where("fcmToken", "==", fcm_token).stream():
                if str(doc.to_dict().get("userId")) != str_user_id:
                    doc.reference.delete()
            token_doc_ref = db.collection("user_fcm_tokens").document(f"{str_user_id}_{fcm_token[-16:]}")
            token_doc_ref.set({
                "userId": str_user_id,
                "fcmToken": fcm_token,
                "deviceType": device_type,
                "updatedAt": firestore_server_timestamp()
            }, merge=True)
            logger.info(f"[FCM] Đã đăng ký device token cho user {str_user_id}")
            return True
        except Exception as e:
            logger.warning(f"[FCM] Không thể lưu device token cho user {str_user_id}: {e}")
            return False

    @classmethod
    def unregister_device_token(cls, user_id: str | int, fcm_token: str) -> bool:
        """Xóa token của máy (khi đăng xuất hoặc FCM báo token không còn dùng được)."""
        if not user_id or not fcm_token:
            return False
        try:
            db.collection("user_fcm_tokens").document(f"{str(user_id)}_{fcm_token[-16:]}").delete()
            return True
        except Exception as e:
            logger.warning(f"[FCM] Không thể xóa device token của user {user_id}: {e}")
            return False

    @classmethod
    def get_user_tokens(cls, user_id: str | int) -> List[str]:
        """Lấy tất cả FCM tokens của một User."""
        str_user_id = str(user_id)
        tokens = []
        try:
            docs = db.collection("user_fcm_tokens").where("userId", "==", str_user_id).stream()
            for doc in docs:
                t = doc.to_dict().get("fcmToken")
                if t:
                    tokens.append(t)
        except Exception as e:
            logger.warning(f"[FCM] Lỗi lấy token của user {str_user_id}: {e}")
        return tokens

    @classmethod
    def send_push_to_user(
        cls,
        user_id: str | int,
        title: str,
        body: str,
        data: Optional[Dict[str, str]] = None
    ) -> int:
        """
        Gửi Push Notification tới tất cả thiết bị của một User qua FCM.
        Trả về số lượng thiết bị nhận thành công.
        """
        str_user_id = str(user_id)
        tokens = cls.get_user_tokens(str_user_id)
        payload_data = {k: str(v) for k, v in (data or {}).items()}

        if not tokens:
            # User chưa có máy nào đăng ký token: chỉ có thông báo trong app
            return 0

        success_count = 0
        for token in tokens:
            try:
                msg = messaging.Message(
                    notification=messaging.Notification(title=title, body=body),
                    data=payload_data,
                    token=token,
                    android=messaging.AndroidConfig(
                        priority="high",
                        notification=messaging.AndroidNotification(channel_id="default", sound="default"),
                    ),
                    apns=messaging.APNSConfig(payload=messaging.APNSPayload(aps=messaging.Aps(sound="default")))
                )
                messaging.send(msg)
                success_count += 1
            except (messaging.UnregisteredError, messaging.SenderIdMismatchError):
                # App đã gỡ / token hết hạn: xóa để lần sau không gửi (và không tốn lượt đọc) nữa
                cls.unregister_device_token(str_user_id, token)
                logger.info(f"[FCM] Đã xóa token không còn hiệu lực {token[:10]}... của user {str_user_id}")
            except Exception as e:
                logger.warning(f"[FCM] Không thể gửi push tới token {token[:10]}...: {e}")

        logger.info(f"[FCM] Đã gửi {success_count}/{len(tokens)} push notifications tới user {str_user_id}")
        return success_count

    @classmethod
    def send_subscription_success_notification(
        cls,
        *,
        user_id: int | str,
        plan_code: str,
        plan_name: str,
        intent_count: int,
        expires_at: Optional[datetime] = None,
    ) -> bool:
        """
        Tạo thông báo in-app (Firestore) và đẩy Push Notification qua FCM khi người dùng
        đăng ký / kích hoạt gói dịch vụ AI thành công.
        """
        try:
            from app.services.notification_service import NotificationService

            exp_text = (
                f"Hiệu lực đến {expires_at.strftime('%d/%m/%Y')}."
                if expires_at
                else "Không giới hạn thời hạn."
            )
            title = "Đăng ký gói AI thành công"
            description = (
                f"Bạn đã kích hoạt {plan_name} ({intent_count} nghiệp vụ AI). {exp_text}"
            )
            NotificationService.create_notification(
                {
                    "userId": str(user_id),
                    "title": title,
                    "description": description,
                    "notificationType": "AI_SUBSCRIPTION_SUCCESS",
                    "icon": "sparkles",
                    "iconColor": "#15803d",
                    "borderColor": "#bbf7d0",
                    "data": {
                        "screen": "SubscriptionPlans",
                        "planCode": str(plan_code or ""),
                    },
                }
            )
            return True
        except Exception as exc:
            logger.warning(
                "[FCM] Không gửi được thông báo đăng ký gói AI cho user %s: %s",
                user_id,
                exc,
            )
            return False

    @classmethod
    def send_subscription_success_async(
        cls,
        *,
        user_id: int | str,
        plan_code: str,
        plan_name: str,
        intent_count: int,
        expires_at: Optional[datetime] = None,
    ) -> None:
        """Chạy gửi FCM + lưu thông báo ở luồng nền để không làm chậm API đăng ký."""
        t = threading.Thread(
            target=cls.send_subscription_success_notification,
            kwargs={
                "user_id": user_id,
                "plan_code": plan_code,
                "plan_name": plan_name,
                "intent_count": intent_count,
                "expires_at": expires_at,
            },
            daemon=True,
        )
        t.start()


def firestore_server_timestamp():
    from firebase_admin import firestore
    return firestore.SERVER_TIMESTAMP
