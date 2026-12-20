"""
Cảnh báo đăng nhập từ thiết bị mới (notificationType = LOGIN_NEW_DEVICE).

- Định danh thiết bị: header X-Device-Id do app mobile sinh 1 lần và lưu trên máy;
  không có thì dùng User-Agent (kém chính xác hơn).
- Thiết bị đã biết lưu ở Firestore `user_known_devices` (cùng chỗ với notifications / FCM token),
  không cần migration MySQL.
- Lần đăng nhập ĐẦU TIÊN của tài khoản chỉ ghi nhận thiết bị, không cảnh báo
  (người dùng vừa đăng ký đã có thông báo "Đăng ký thành công").
- Chạy nền, mọi lỗi chỉ ghi log: không bao giờ làm hỏng hay làm chậm việc đăng nhập.
"""
import hashlib
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

logger = logging.getLogger(__name__)

# Giờ Việt Nam (UTC+7, không có giờ mùa hè) — không phụ thuộc gói tzdata của hệ điều hành
VN_TZ = timezone(timedelta(hours=7))

COLLECTION = "user_known_devices"
ENABLED_ENV = "LOGIN_NEW_DEVICE_ALERT"


def fingerprint(client: Optional[dict]) -> Optional[str]:
    client = client or {}
    source = client.get("device_id") or client.get("user_agent")
    if not source:
        return None
    return hashlib.sha256(source.strip().lower().encode("utf-8")).hexdigest()[:32]


def device_label(client: Optional[dict]) -> str:
    client = client or {}
    name = client.get("device_name")
    if name:
        return name
    ua = (client.get("user_agent") or "").lower()
    if "android" in ua or "okhttp" in ua:
        return "Thiết bị Android"
    if "iphone" in ua or "ipad" in ua or "darwin" in ua or "cfnetwork" in ua:
        return "Thiết bị iOS"
    if "mozilla" in ua:
        return "Trình duyệt web"
    return "Thiết bị không xác định"


class DeviceStore(Protocol):
    def has_any(self, user_id: str) -> bool: ...
    def exists(self, user_id: str, fp: str) -> bool: ...
    def save(self, user_id: str, fp: str, info: dict) -> None: ...


class FirestoreDeviceStore:
    def _col(self):
        from app.configs.firebase import db
        return db.collection(COLLECTION)

    def has_any(self, user_id: str) -> bool:
        return any(True for _ in self._col().where("userId", "==", user_id).limit(1).stream())

    def exists(self, user_id: str, fp: str) -> bool:
        return self._col().document(f"{user_id}_{fp}").get().exists

    def save(self, user_id: str, fp: str, info: dict) -> None:
        self._col().document(f"{user_id}_{fp}").set({"userId": user_id, "fingerprint": fp, **info}, merge=True)


def check_new_device(user_id, client: Optional[dict], store: Optional[DeviceStore] = None,
                     notify=None, now: Optional[datetime] = None) -> bool:
    """Trả về True nếu đã gửi cảnh báo thiết bị mới."""
    fp = fingerprint(client)
    if not fp:
        return False
    store = store or FirestoreDeviceStore()
    uid = str(user_id)
    now = now or datetime.now(VN_TZ)
    info = {
        "deviceName": device_label(client),
        "lastIp": (client or {}).get("ip_address"),
        "lastLoginAt": now.isoformat(),
    }

    if store.exists(uid, fp):
        store.save(uid, fp, info)
        return False

    is_first_device = not store.has_any(uid)
    store.save(uid, fp, {**info, "firstSeenAt": now.isoformat()})
    if is_first_device:
        return False

    if notify is None:
        from app.services.notification_service import NotificationService
        notify = NotificationService.create_notification
    ip = info["lastIp"] or "không rõ"
    notify({
        "userId": uid,
        "title": "Đăng nhập từ thiết bị mới 🔐",
        "description": (
            f"Tài khoản của bạn vừa đăng nhập trên {info['deviceName']} (IP {ip}) "
            f"lúc {now.strftime('%H:%M %d/%m/%Y')}. Nếu không phải bạn, hãy đổi mật khẩu ngay."
        ),
        "icon": "shield",
        "iconColor": "#FFFFFF",
        "borderColor": "#DC2626",
        "notificationType": "LOGIN_NEW_DEVICE",
        "isRead": False,
    })
    return True


def notify_if_new_device_async(user_id, client: Optional[dict]) -> None:
    """Gọi sau khi đăng nhập thành công; chạy nền để không làm chậm response đăng nhập."""
    if os.getenv(ENABLED_ENV, "true").strip().lower() in ("0", "false", "no", "off"):
        return

    def _run():
        try:
            check_new_device(user_id, client)
        except Exception as e:
            logger.warning(f"[LoginDevice] Không kiểm tra được thiết bị mới cho user {user_id}: {e}")

    threading.Thread(target=_run, daemon=True).start()
