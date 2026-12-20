import logging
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
    def unregister_all_user_tokens(cls, user_id: str | int) -> int:
        """
        Gỡ MỌI máy của tài khoản, gọi khi thu hồi toàn bộ phiên (đổi / đặt lại mật khẩu,
        admin khóa) để máy đã bị đăng xuất thôi nhận push. Không ném lỗi.
        """
        try:
            count = 0
            for doc in db.collection("user_fcm_tokens").where("userId", "==", str(user_id)).stream():
                doc.reference.delete()
                count += 1
            return count
        except Exception as e:
            logger.warning(f"[FCM] Không thể gỡ token của user {user_id}: {e}")
            return 0

    @classmethod
    def get_all_tokens(cls) -> List[tuple]:
        """(userId, token) của mọi thiết bị đã đăng ký, bỏ trùng theo token."""
        pairs: List[tuple] = []
        seen = set()
        try:
            for doc in db.collection("user_fcm_tokens").stream():
                d = doc.to_dict() or {}
                t = d.get("fcmToken")
                if t and t not in seen:
                    seen.add(t)
                    pairs.append((str(d.get("userId") or ""), t))
        except Exception as e:
            logger.warning(f"[FCM] Lỗi lấy danh sách token: {e}")
        return pairs

    @classmethod
    def send_push_to_all(cls, title: str, body: str, data: Optional[Dict[str, str]] = None) -> int:
        """
        Gửi push tới TẤT CẢ thiết bị (thông báo hệ thống / bảo trì gửi "ALL").
        Gửi theo lô 500 token (giới hạn FCM multicast); token đã chết thì xoá.
        Trả về số thiết bị nhận thành công.
        """
        pairs = cls.get_all_tokens()
        payload_data = {k: str(v) for k, v in (data or {}).items()}
        success = 0
        for i in range(0, len(pairs), 500):
            batch = pairs[i:i + 500]
            try:
                msg = messaging.MulticastMessage(
                    notification=messaging.Notification(title=title, body=body),
                    data=payload_data,
                    tokens=[t for _, t in batch],
                    android=messaging.AndroidConfig(
                        priority="high",
                        notification=messaging.AndroidNotification(channel_id="default", sound="default"),
                    ),
                    apns=messaging.APNSConfig(payload=messaging.APNSPayload(aps=messaging.Aps(sound="default"))),
                )
                resp = messaging.send_each_for_multicast(msg)
                success += resp.success_count
                for (uid, token), r in zip(batch, resp.responses):
                    if not r.success and isinstance(
                        r.exception, (messaging.UnregisteredError, messaging.SenderIdMismatchError)
                    ):
                        cls.unregister_device_token(uid, token)
            except Exception as e:
                logger.warning(f"[FCM] Lỗi gửi push hàng loạt ({len(batch)} token): {e}")
        logger.info(f"[FCM] Đã gửi push tới {success}/{len(pairs)} thiết bị (ALL)")
        return success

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


def firestore_server_timestamp():
    from firebase_admin import firestore
    return firestore.SERVER_TIMESTAMP
