import json
import logging
import asyncio
import os
import time
import uuid
import threading
from datetime import datetime, date
from decimal import Decimal
from typing import Dict, Set, Any, Optional, List
# pyrefly: ignore [missing-import]
from fastapi import WebSocket
# pyrefly: ignore [missing-import]
from starlette.websockets import WebSocketState
from app.configs.cookie import JWT_ACCESS_COOKIE_NAME
from app.configs.jwt import decode_access_token, ADMIN_PERMISSION_PREFIXES

logger = logging.getLogger(__name__)

# Định danh riêng của tiến trình worker hiện tại (hỗ trợ đồng bộ sự kiện khi chạy uvicorn --workers N)
_WORKER_PID = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
_BE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_MAX_RELAY_EVENTS = 50
_RELAY_POLL_INTERVAL = 0.5
_relay_file_lock = threading.Lock()

# Quy tắc mở rộng scope liên đới cho đúng 8 phân hệ của Admin v1
RELATED_ADMIN_SCOPES: Dict[str, List[str]] = {
    "all": [
        "all", "dashboard", "users", "products", "transactions",
        "voice", "datasets", "system_logs", "rbac",
    ],
    "dashboard": ["dashboard"],
    "users": ["users", "dashboard"],
    "products": ["products", "dashboard"],
    "inventory": ["products", "dashboard"],
    "transactions": ["transactions", "products", "dashboard"],
    "report": ["transactions", "products", "dashboard"],
    "voice": ["voice", "datasets", "dashboard"],
    "datasets": ["datasets", "dashboard"],
    "system_logs": ["system_logs", "dashboard"],
    "rbac": ["rbac", "users"],
    "api_write": ["all", "dashboard"],
}


def _admin_relay_file() -> str:
    return os.getenv("ADMIN_REALTIME_STATE_FILE") or os.path.join(_BE_ROOT, "runtime", "admin_realtime_events.json")


def expand_admin_scopes(primary_scope: str, extra_scopes: Optional[List[str]] = None) -> List[str]:
    """Chuẩn hóa danh sách các phân hệ Admin bị ảnh hưởng bởi một thay đổi."""
    norm_primary = (primary_scope or "all").strip().lower()
    ordered: List[str] = []
    for s in [norm_primary, *(RELATED_ADMIN_SCOPES.get(norm_primary, [])), *(extra_scopes or [])]:
        clean = str(s or "").strip().lower()
        if clean and clean not in ordered:
            ordered.append(clean)
    return ordered or ["all"]


def serialize_ws_data(obj: Any) -> Any:
    """
    Chuyển đổi đệ quy các kiểu dữ liệu đặc thù (Decimal, datetime, date)
    sang kiểu chuẩn JSON mà frontend có thể parse trực tiếp.
    """
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: serialize_ws_data(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [serialize_ws_data(item) for item in obj]
    return obj


class WebSocketManager:
    """
    Quản lý kết nối WebSocket & SSE cho các kênh:
    - /ws/admin & /admin/realtime/stream: Kênh realtime toàn diện cho giao diện Admin (đa phân hệ & đa worker).
    - /ws/reports & /ws/dashboard: Cập nhật realtime số liệu Doanh thu, Mua hàng, Chi phí, Công nợ, Lợi nhuận, Tồn kho.
    - /ws/closing: Tiến trình chốt sổ (CLOSING_*).

    Phân lập tuyệt đối theo user_id cho người dùng cuối; kênh Admin yêu cầu quyền khu vực quản trị.
    """

    def __init__(self):
        # user_id -> Set[WebSocket]
        self._report_connections: Dict[int, Set[WebSocket]] = {}
        self._closing_connections: Dict[int, Set[WebSocket]] = {}
        # Admin WebSocket -> Set[scope] (None = nhận tất cả scopes)
        self._admin_connections: Dict[WebSocket, Optional[Set[str]]] = {}
        # Admin SSE queues -> Set[scope] (None = nhận tất cả scopes)
        self._admin_sse_queues: Dict[asyncio.Queue, Optional[Set[str]]] = {}
        # Trạng thái đồng bộ liên worker
        self._relay_task: Optional[asyncio.Task] = None
        self._last_relay_mtime: Optional[float] = None
        self._seen_event_ids: Set[str] = set()

    # =========================================================
    # ADMIN REALTIME (WEBSOCKET + SSE + MULTI-WORKER RELAY)
    # =========================================================
    async def connect_admin(self, websocket: WebSocket, scopes: Optional[Set[str]] = None):
        """Chấp nhận kết nối WebSocket cho Admin Dashboard & toàn bộ trang quản trị."""
        if websocket.client_state == WebSocketState.CONNECTING:
            await websocket.accept()
        clean_scopes = {s.strip().lower() for s in scopes if s and s.strip()} if scopes else None
        self._admin_connections[websocket] = clean_scopes or None
        self._ensure_relay_watcher()
        logger.info(f"Admin connected to /ws/admin. Active admin sockets: {len(self._admin_connections)}")

    def update_admin_scopes(self, websocket: WebSocket, scopes: Optional[List[str]] = None):
        """Cập nhật bộ lọc phân hệ (scopes) mà phiên Admin WebSocket muốn nhận."""
        if websocket not in self._admin_connections:
            return
        if not scopes or "all" in {str(s).strip().lower() for s in scopes}:
            self._admin_connections[websocket] = None
        else:
            self._admin_connections[websocket] = {str(s).strip().lower() for s in scopes if str(s).strip()}

    def disconnect_admin(self, websocket: WebSocket):
        """Ngắt kết nối WebSocket của Admin."""
        self._admin_connections.pop(websocket, None)
        logger.info(f"Admin disconnected from /ws/admin. Active admin sockets: {len(self._admin_connections)}")

    def subscribe_admin_sse(self, scopes: Optional[List[str]] = None) -> asyncio.Queue:
        """Đăng ký hàng đợi nhận sự kiện Server-Sent Events (SSE) cho Admin."""
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        if not scopes or "all" in {str(s).strip().lower() for s in scopes}:
            self._admin_sse_queues[q] = None
        else:
            self._admin_sse_queues[q] = {str(s).strip().lower() for s in scopes if str(s).strip()}
        self._ensure_relay_watcher()
        return q

    def unsubscribe_admin_sse(self, q: asyncio.Queue):
        """Hủy đăng ký hàng đợi SSE của Admin."""
        self._admin_sse_queues.pop(q, None)

    def has_admin_listeners(self) -> bool:
        return bool(self._admin_connections or self._admin_sse_queues)

    @staticmethod
    def _matches_admin_filter(sub_scopes: Optional[Set[str]], event_scopes: List[str]) -> bool:
        if not sub_scopes or "all" in sub_scopes or "all" in event_scopes:
            return True
        return bool(sub_scopes.intersection(event_scopes))

    async def broadcast_admin_payload(self, payload: Dict[str, Any], event_scopes: Optional[List[str]] = None):
        """Đẩy trực tiếp gói tin JSON tới các Admin WebSocket và SSE trong tiến trình hiện tại."""
        if not self.has_admin_listeners():
            return

        scopes = event_scopes or payload.get("data", {}).get("scopes") or [payload.get("data", {}).get("scope", "all")]
        serialized = serialize_ws_data(payload)
        message_str = json.dumps(serialized, ensure_ascii=False)

        # 1. WebSocket listeners
        dead_ws = []
        for ws, sub_scopes in list(self._admin_connections.items()):
            if not self._matches_admin_filter(sub_scopes, scopes):
                continue
            try:
                await ws.send_text(message_str)
            except Exception:
                dead_ws.append(ws)
        for ws in dead_ws:
            self._admin_connections.pop(ws, None)

        # 2. SSE listeners
        dead_queues = []
        for q, sub_scopes in list(self._admin_sse_queues.items()):
            if not self._matches_admin_filter(sub_scopes, scopes):
                continue
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(serialized)
            except Exception:
                dead_queues.append(q)
        for q in dead_queues:
            self._admin_sse_queues.pop(q, None)

    async def notify_admin_updated(
        self,
        scope: str = "all",
        detail: Optional[Dict[str, Any]] = None,
        scopes: Optional[List[str]] = None,
        action: Optional[str] = None,
        event_id: Optional[str] = None,
    ):
        """Broadcast sự kiện thay đổi dữ liệu realtime tới toàn bộ trình duyệt Admin đang mở."""
        resolved_scopes = expand_admin_scopes(scope, scopes)
        eid = event_id or uuid.uuid4().hex[:16]
        self._remember_event_id(eid)

        payload = {
            "event": "ADMIN_DATA_CHANGED",
            "data": {
                "event_id": eid,
                "scope": (scope or "all").strip().lower(),
                "scopes": resolved_scopes,
                "action": action or "updated",
                "detail": serialize_ws_data(detail or {}),
                "timestamp": datetime.utcnow().isoformat(),
            },
        }
        await self.broadcast_admin_payload(payload, event_scopes=resolved_scopes)

    def _remember_event_id(self, event_id: str):
        self._seen_event_ids.add(event_id)
        if len(self._seen_event_ids) > 500:
            # Giữ tập ID gọn nhẹ
            self._seen_event_ids = set(list(self._seen_event_ids)[-250:])

    def _ensure_relay_watcher(self):
        """Khởi chạy background task theo dõi sự kiện từ các worker khác (nếu đang có event loop)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._relay_task is None or self._relay_task.done():
            # Đánh dấu mtime hiện tại để không phát lại các sự kiện cũ trước khi Admin mở trang
            try:
                path = _admin_relay_file()
                if os.path.exists(path):
                    self._last_relay_mtime = os.path.getmtime(path)
                    with open(path, encoding="utf-8") as f:
                        existing = json.load(f)
                    for item in (existing.get("events") or []) if isinstance(existing, dict) else []:
                        if isinstance(item, dict) and item.get("event_id"):
                            self._remember_event_id(str(item["event_id"]))
            except Exception:
                pass
            self._relay_task = loop.create_task(self._relay_watch_loop())

    async def _relay_watch_loop(self):
        """
        Đồng bộ realtime giữa nhiều Uvicorn workers (`--workers 4`):
        - Theo dõi file trạng thái chung (0.5s/lần) mà không tạo tải DB.
        - Đồng thời xóa cache phân quyền local khi worker khác cập nhật RBAC hoặc khóa/mở khóa User.
        """
        while True:
            try:
                await asyncio.sleep(_RELAY_POLL_INTERVAL)
                path = _admin_relay_file()
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    continue
                if self._last_relay_mtime is not None and mtime == self._last_relay_mtime:
                    continue
                self._last_relay_mtime = mtime

                try:
                    with open(path, encoding="utf-8") as f:
                        raw = json.load(f)
                except Exception:
                    continue

                events = raw.get("events") if isinstance(raw, dict) else None
                if not isinstance(events, list):
                    continue

                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    eid = str(ev.get("event_id") or "")
                    if not eid or eid in self._seen_event_ids:
                        continue
                    self._remember_event_id(eid)

                    if ev.get("pid") == _WORKER_PID:
                        continue

                    ev_scopes = ev.get("scopes") or [ev.get("scope", "all")]
                    # Đồng bộ xóa cache quyền trên mọi worker ngay khi RBAC hoặc trạng thái User đổi
                    if any(s in ("rbac", "users", "all") for s in ev_scopes):
                        try:
                            from app.services.permission_service import PermissionService
                            target_uid = (ev.get("detail") or {}).get("user_id")
                            PermissionService.clear_cache(int(target_uid) if target_uid and str(target_uid).isdigit() else None)
                        except Exception:
                            pass

                    if self.has_admin_listeners():
                        payload = {
                            "event": "ADMIN_DATA_CHANGED",
                            "data": {
                                "event_id": eid,
                                "scope": ev.get("scope", "all"),
                                "scopes": ev_scopes,
                                "action": ev.get("action", "updated"),
                                "detail": ev.get("detail") or {},
                                "timestamp": ev.get("timestamp") or datetime.utcnow().isoformat(),
                            },
                        }
                        await self.broadcast_admin_payload(payload, event_scopes=ev_scopes)
            except asyncio.CancelledError:
                break
            except Exception as err:
                logger.debug(f"[AdminRealtimeRelay] Watch error: {err}")

    async def connect_report(self, websocket: WebSocket, user_id: int, period: str = "DAY"):
        """Chấp nhận kết nối và thêm vào nhóm theo dõi Dashboard & Report của user_id."""
        if websocket.client_state == WebSocketState.CONNECTING:
            await websocket.accept()

        if user_id not in self._report_connections:
            self._report_connections[user_id] = set()
        self._report_connections[user_id].add(websocket)
        logger.info(f"User {user_id} connected to Dashboard/Report WebSocket. Active sockets: {len(self._report_connections[user_id])}")

    def disconnect_report(self, websocket: WebSocket, user_id: int):
        """Hủy theo dõi socket khỏi nhóm Report & Dashboard."""
        if user_id in self._report_connections:
            self._report_connections[user_id].discard(websocket)
            if not self._report_connections[user_id]:
                del self._report_connections[user_id]
        logger.info(f"User {user_id} disconnected from Dashboard/Report WebSocket")

    async def connect_closing(self, websocket: WebSocket, user_id: int):
        """Chấp nhận kết nối kênh chốt sổ."""
        if websocket.client_state == WebSocketState.CONNECTING:
            await websocket.accept()

        if user_id not in self._closing_connections:
            self._closing_connections[user_id] = set()
        self._closing_connections[user_id].add(websocket)
        logger.info(f"User {user_id} connected to /ws/closing. Active sockets: {len(self._closing_connections[user_id])}")

    def disconnect_closing(self, websocket: WebSocket, user_id: int):
        """Hủy theo dõi socket kênh chốt sổ."""
        if user_id in self._closing_connections:
            self._closing_connections[user_id].discard(websocket)
            if not self._closing_connections[user_id]:
                del self._closing_connections[user_id]
        logger.info(f"User {user_id} disconnected from /ws/closing")

    async def notify_report_updated(
        self,
        user_id: int,
        transaction_id: Optional[int] = None,
        affected: Optional[list] = None,
        affected_periods: Optional[list] = None,
        live_data: Optional[dict] = None,
        db_session: Optional[Any] = None
    ):
        """
        Broadcast sự kiện thay đổi dữ liệu đến tất cả socket đang mở của user_id.
        Tự động đính kèm toàn bộ snapshot mới nhất (live_report & dashboard),
        giúp ứng dụng Frontend có thể hiển thị tức thì mà không cần round-trip gọi lại REST API.
        """
        if user_id not in self._report_connections or not self._report_connections[user_id]:
            return

        live_report = live_data
        dashboard_summary = None

        # Tự động tính toán số liệu realtime nếu chưa được truyền vào
        if not live_report:
            sess_obj = None
            is_own_session = False
            try:
                from app.configs import database as db_config
                from app.services.report_service import ReportService
                if db_session is not None:
                    sess_obj = db_session
                else:
                    sess_obj = db_config.get_db_session()
                    is_own_session = True

                live_report = ReportService.get_live_report(sess_obj, user_id, {"period_type": "DAY"})
                dashboard_summary = ReportService.get_summary_report(sess_obj, user_id, {"period_type": "DAY"})
            except Exception as err:
                logger.warning(f"Could not compute live report for user {user_id}: {err}")
                if is_own_session and sess_obj:
                    try:
                        sess_obj.rollback()
                    except Exception:
                        pass
                live_report = None
                dashboard_summary = None
            finally:
                if is_own_session and sess_obj:
                    try:
                        sess_obj.close()
                    except Exception:
                        pass

        serialized_live = serialize_ws_data(live_report)
        serialized_dashboard = serialize_ws_data(dashboard_summary)

        # 1. Sự kiện REPORT_UPDATED (kèm full snapshot)
        report_payload = {
            "event": "REPORT_UPDATED",
            "data": {
                "transaction_id": transaction_id,
                "report_type": "LIVE",
                "affected_periods": affected_periods or ["DAY", "MONTH", "QUARTER", "YEAR"],
                "affected": affected or ["sales", "purchase", "expense", "profit", "debt", "inventory"],
                "live_report": serialized_live,
                "dashboard": serialized_dashboard
            }
        }
        await self._send_to_user(self._report_connections, user_id, report_payload)

        # 2. Sự kiện DASHBOARD_UPDATED (dành riêng cho component Dashboard trên Mobile/Web)
        dashboard_payload = {
            "event": "DASHBOARD_UPDATED",
            "data": serialized_dashboard or (serialized_live.get("summary") if serialized_live else {})
        }
        await self._send_to_user(self._report_connections, user_id, dashboard_payload)

    async def send_report_update(
        self,
        user_id: int,
        transaction_id: Optional[int] = None,
        affected: Optional[list] = None,
        affected_periods: Optional[list] = None,
        live_data: Optional[dict] = None,
        db_session: Optional[Any] = None
    ):
        """Tên hàm tương thích ngược."""
        await self.notify_report_updated(
            user_id=user_id,
            transaction_id=transaction_id,
            affected=affected,
            affected_periods=affected_periods,
            live_data=live_data,
            db_session=db_session
        )

    async def notify_closing_event(
        self,
        user_id: int,
        event_name: str,
        data: Dict[str, Any]
    ):
        """
        Gửi sự kiện chốt sổ tới người dùng:
        - CLOSING_CONFIRMATION_REQUIRED
        - CLOSING_COMPLETED
        - CLOSING_REPORT_SENT
        - CLOSING_REPORT_FAILED
        """
        payload = {
            "event": event_name,
            "data": serialize_ws_data(data)
        }
        await self._send_to_user(self._closing_connections, user_id, payload)

    async def _send_to_user(
        self,
        connection_map: Dict[int, Set[WebSocket]],
        user_id: int,
        payload: Dict[str, Any]
    ):
        """Gửi chuỗi JSON an toàn đến toàn bộ active websockets của user."""
        if user_id not in connection_map or not connection_map[user_id]:
            return

        dead_connections = set()
        message_str = json.dumps(serialize_ws_data(payload), ensure_ascii=False)

        for ws in list(connection_map[user_id]):
            try:
                await ws.send_text(message_str)
            except Exception as e:
                logger.warning(f"Error sending message to user {user_id}: {e}")
                dead_connections.add(ws)

        for dead_ws in dead_connections:
            connection_map[user_id].discard(dead_ws)
        if user_id in connection_map and not connection_map[user_id]:
            del connection_map[user_id]

    def start_relay(self):
        """Khởi chạy trình lắng nghe sự kiện liên worker ngay từ lifespan."""
        self._ensure_relay_watcher()

    def stop_relay(self):
        """Dừng trình lắng nghe sự kiện liên worker khi tắt tiến trình."""
        if self._relay_task and not self._relay_task.done():
            self._relay_task.cancel()
        self._relay_task = None


# Global singleton instance
ws_manager = WebSocketManager()


def _append_relay_event(
    event_id: str,
    scope: str,
    scopes: List[str],
    action: str,
    detail: Optional[Dict[str, Any]],
):
    """Ghi sự kiện vào ring-buffer dùng chung giữa các Uvicorn workers (atomic replace)."""
    path = _admin_relay_file()
    try:
        with _relay_file_lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            events: List[Dict[str, Any]] = []
            try:
                if os.path.exists(path):
                    with open(path, encoding="utf-8") as f:
                        raw = json.load(f)
                    if isinstance(raw, dict) and isinstance(raw.get("events"), list):
                        events = raw["events"]
            except Exception:
                events = []

            events.append({
                "event_id": event_id,
                "pid": _WORKER_PID,
                "scope": scope,
                "scopes": scopes,
                "action": action,
                "detail": serialize_ws_data(detail or {}),
                "timestamp": datetime.utcnow().isoformat(),
            })
            if len(events) > _MAX_RELAY_EVENTS:
                events = events[-_MAX_RELAY_EVENTS:]

            tmp_path = f"{path}.{_WORKER_PID}.{uuid.uuid4().hex[:6]}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump({"updated_at": time.time(), "events": events}, f, ensure_ascii=False)
            os.replace(tmp_path, path)
    except Exception as exc:
        logger.debug(f"[AdminRealtimeRelay] Write skipped: {exc}")


def trigger_admin_update(
    scope: str = "all",
    detail: Optional[Dict[str, Any]] = None,
    scopes: Optional[List[str]] = None,
    action: str = "updated",
):
    """
    Helper đồng bộ/bất đồng bộ an toàn: đẩy sự kiện realtime tới toàn bộ phiên Admin đang mở
    trên cả tiến trình hiện tại (0ms) lẫn các Uvicorn workers khác (<500ms).
    """
    norm_scope = (scope or "all").strip().lower()
    resolved_scopes = expand_admin_scopes(norm_scope, scopes)
    event_id = uuid.uuid4().hex[:16]
    ws_manager._remember_event_id(event_id)

    # 1. Ghi vào bus liên worker để các worker khác cùng phát sự kiện / xóa cache RBAC
    _append_relay_event(
        event_id=event_id,
        scope=norm_scope,
        scopes=resolved_scopes,
        action=action,
        detail=detail,
    )

    # 2. Đẩy tức thì cho các WebSocket & SSE trong tiến trình hiện tại
    if not ws_manager.has_admin_listeners():
        return

    try:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                ws_manager.notify_admin_updated(
                    scope=norm_scope,
                    detail=detail,
                    scopes=resolved_scopes,
                    action=action,
                    event_id=event_id,
                )
            )
        except RuntimeError:
            asyncio.run(
                ws_manager.notify_admin_updated(
                    scope=norm_scope,
                    detail=detail,
                    scopes=resolved_scopes,
                    action=action,
                    event_id=event_id,
                )
            )
    except Exception as e:
        logger.debug(f"Failed to trigger admin socket update: {e}")


def trigger_report_update(
    user_id: int,
    transaction_id: Optional[int] = None,
    affected: Optional[list] = None,
    affected_periods: Optional[list] = None
):
    """
    Helper đồng bộ/bất đồng bộ an toàn: Gọi từ bất kỳ đâu (controller, service, route, sync/async)
    để kích hoạt cập nhật Socket cho Dashboard, Report của User và toàn bộ trang Admin.
    """
    try:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                ws_manager.notify_report_updated(
                    user_id=user_id,
                    transaction_id=transaction_id,
                    affected=affected,
                    affected_periods=affected_periods
                )
            )
        except RuntimeError:
            asyncio.run(
                ws_manager.notify_report_updated(
                    user_id=user_id,
                    transaction_id=transaction_id,
                    affected=affected,
                    affected_periods=affected_periods
                )
            )
    except Exception as e:
        logger.warning(f"Failed to trigger report socket update for user {user_id}: {e}")

    extra_scopes = ["transactions", "dashboard"]
    if not affected or any(a in ("sales", "purchase", "inventory") for a in affected):
        extra_scopes.append("products")
    trigger_admin_update(
        scope="transactions",
        scopes=extra_scopes,
        action="report_updated",
        detail={"user_id": user_id, "transaction_id": transaction_id, "affected": affected},
    )


def authenticate_websocket(token: Optional[str]) -> int:
    """
    Xác thực JWT token từ WebSocket query param hoặc Authorization header.
    Trả về user_id (int) nếu hợp lệ.
    """
    if not token:
        raise ValueError("Thiếu authentication token cho WebSocket")
    if token.startswith("Bearer "):
        token = token[7:]
    payload = decode_access_token(token)
    user_id = payload.get("sub") or payload.get("user_id") or payload.get("id")
    if not user_id:
        raise ValueError("Token không chứa user id hợp lệ")
    return int(user_id)


def extract_websocket_token(
    websocket: WebSocket,
    token: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Optional[str]:
    """Trích xuất JWT từ HttpOnly Cookie (ưu tiên cho Web Admin), Query param hoặc Authorization Header."""
    raw = (
        websocket.cookies.get(JWT_ACCESS_COOKIE_NAME)
        or token
        or access_token
    )
    if not raw:
        auth_header = websocket.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            raw = auth_header[7:].strip()
    if raw and raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    return raw.strip() if raw else None


def authenticate_admin_websocket(
    websocket: WebSocket,
    token: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Xác thực & kiểm tra quyền khu vực quản trị cho kết nối Admin WebSocket:
    - Hỗ trợ Cookie HttpOnly (`access_token`), query `token`/`access_token`, hoặc Bearer header.
    - Kiểm tra user tồn tại, không bị khóa và có vai trò ADMIN hoặc ít nhất 1 quyền quản trị.
    """
    auth_token = extract_websocket_token(websocket, token=token, access_token=access_token)
    if not auth_token:
        raise PermissionError("Thiếu token xác thực")

    user_id = authenticate_websocket(auth_token)
    from app.services.permission_service import PermissionService

    access = PermissionService.get_user_access(user_id)
    if not access.exists:
        raise PermissionError("Tài khoản không tồn tại hoặc phiên đăng nhập không hợp lệ")
    if access.is_locked:
        raise PermissionError("Tài khoản quản trị đang bị khóa")
    if not (access.is_admin or any(p.startswith(ADMIN_PERMISSION_PREFIXES) for p in access.permissions)):
        raise PermissionError("Bạn không có quyền truy cập kênh realtime quản trị")

    return {
        "user_id": user_id,
        "role": access.role_name,
        "is_admin": access.is_admin,
        "permissions": sorted(access.permissions),
    }
