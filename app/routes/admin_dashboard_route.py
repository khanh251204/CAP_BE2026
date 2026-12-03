"""
Admin Dashboard — Router

Endpoints:
  GET /admin/dashboard                    — Tổng quan hệ thống (System KPIs, Voice AI, Activity, Dataset, Recent Activity, Health)
  GET /admin/dashboard/trends             — Xu hướng hoạt động hệ thống theo ngày (New users, Transactions, Voice)
  GET /admin/dashboard/top-products        — Deprecated: Trả danh sách rỗng (Admin không quản lý chỉ số kinh doanh)
  GET /admin/dashboard/expense-categories — Deprecated: Trả danh sách rỗng (Admin không quản lý cơ cấu chi phí)

Authorization: JWT + quyền admin_* (require_admin_area + require_permission)
"""
from typing import Optional, List
import asyncio
import json
from datetime import datetime
from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.configs.database import get_db, get_db_session
from app.configs.jwt import authenticate_user, require_permission, require_admin_area
from app.services.websocket_manager import (
    ws_manager,
    authenticate_admin_websocket,
    serialize_ws_data,
)
from app.schemas.admin_dashboard_schema import (
    AdminDashboardResponse,
    AdminActivityTrendItem,
    AdminDashboardTopProductItem,
    AdminDashboardExpenseCategoryItem,
)
from app.services.admin_dashboard_service import AdminDashboardService


router = APIRouter(
    prefix="/admin/dashboard",
    tags=["Admin - Dashboard"],
    dependencies=[Depends(require_admin_area)]
)


@router.get(
    "",
    response_model=AdminDashboardResponse,
    summary="Xem tổng quan hệ thống Admin Dashboard",
    description=(
        "Cung cấp toàn diện tình trạng vận hành hệ thống VoiceCash: "
        "System KPIs (User, Transaction, Voice), Voice AI Processing & Trend, "
        "User & Transaction Activity, Data Lake/Dataset summary, Recent activity và System health."
    ),
    dependencies=[Depends(require_permission("admin_dashboard:read"))],
)
def get_admin_dashboard(
    period_type: Optional[str] = Query(None, description="Loại kỳ: DAY, WEEK, MONTH, QUARTER, YEAR, CUSTOM"),
    date_from: Optional[str] = Query(None, alias="from", description="Từ ngày (YYYY-MM-DD hoặc ISO 8601)"),
    date_to: Optional[str] = Query(None, alias="to", description="Đến ngày (YYYY-MM-DD hoặc ISO 8601)"),
    user_id: Optional[int] = Query(None, description="Lọc theo ID người dùng cụ thể"),
    db: Session = Depends(get_db),
):
    return AdminDashboardService.get_dashboard(
        db=db,
        period_type=period_type,
        from_date=date_from,
        to_date=date_to,
        user_id=user_id,
    )


@router.get(
    "/trends",
    response_model=List[AdminActivityTrendItem],
    summary="Xem xu hướng hoạt động hệ thống theo ngày (Admin)",
    description="Thống kê lượng người dùng mới, giao dịch và lượt xử lý giọng nói theo từng ngày trong kỳ.",
    dependencies=[Depends(require_permission("admin_dashboard:read"))],
)
def get_dashboard_trends(
    period_type: Optional[str] = Query(None, description="Loại kỳ: DAY, WEEK, MONTH, QUARTER, YEAR, CUSTOM"),
    date_from: Optional[str] = Query(None, alias="from", description="Từ ngày (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, alias="to", description="Đến ngày (YYYY-MM-DD)"),
    user_id: Optional[int] = Query(None, description="Lọc theo ID người dùng cụ thể"),
    db: Session = Depends(get_db),
):
    return AdminDashboardService.get_trends(
        db=db,
        period_type=period_type,
        from_date=date_from,
        to_date=date_to,
        user_id=user_id,
    )


@router.get(
    "/top-products",
    response_model=List[AdminDashboardTopProductItem],
    summary="Top sản phẩm (Tương thích ngược trên Admin Dashboard)",
    description="Admin Dashboard v1 tập trung vào chỉ số hệ thống và Voice AI; chỉ số sản phẩm kinh doanh thuộc User Report.",
    dependencies=[Depends(require_permission("admin_dashboard:read"))],
)
def get_top_products(
    db: Session = Depends(get_db),
):
    return AdminDashboardService.get_top_products(db=db)


@router.get(
    "/expense-categories",
    response_model=List[AdminDashboardExpenseCategoryItem],
    summary="Cơ cấu chi phí (Tương thích ngược trên Admin Dashboard)",
    description="Admin Dashboard v1 tập trung vào chỉ số hệ thống và Voice AI; cơ cấu chi phí kinh doanh thuộc User Report.",
    dependencies=[Depends(require_permission("admin_dashboard:read"))],
)
def get_expense_categories(
    db: Session = Depends(get_db),
):
    return AdminDashboardService.get_expense_categories(db=db)


# ==============================================================================
# REALTIME CHANNELS CHO TOÀN BỘ ADMIN (WEBSOCKET + SERVER-SENT EVENTS)
# ==============================================================================

ws_admin_router = APIRouter(tags=["Admin - Realtime WebSocket"])
realtime_admin_router = APIRouter(
    prefix="/admin/realtime",
    tags=["Admin - Realtime WebSocket"],
    dependencies=[Depends(require_admin_area)],
)


def _parse_scope_param(raw: Optional[str]) -> Optional[List[str]]:
    if not raw:
        return None
    items = [s.strip().lower() for s in str(raw).split(",") if s and s.strip()]
    return items or None


def _compute_dashboard_snapshot(
    period_type: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    with get_db_session() as db:
        data = AdminDashboardService.get_dashboard(
            db=db,
            period_type=period_type,
            from_date=date_from,
            to_date=date_to,
            user_id=user_id,
        )
        return serialize_ws_data(data)


@ws_admin_router.websocket("/ws/admin")
async def admin_realtime_ws(
    websocket: WebSocket,
    token: Optional[str] = Query(None, description="JWT token (tùy chọn nếu đã có HttpOnly cookie)"),
    access_token: Optional[str] = Query(None, description="Bí danh cho token"),
    scopes: Optional[str] = Query(
        None,
        description="Danh sách phân hệ phân tách bởi dấu phẩy (vd: dashboard,users,transactions). Mặc định: tất cả.",
    ),
    initial: bool = Query(False, description="Nếu true, gửi kèm snapshot Admin Dashboard ngay khi kết nối"),
    period_type: Optional[str] = Query(None, description="Loại kỳ cho snapshot Dashboard ban đầu"),
    date_from: Optional[str] = Query(None, alias="from", description="Từ ngày cho snapshot ban đầu"),
    date_to: Optional[str] = Query(None, alias="to", description="Đến ngày cho snapshot ban đầu"),
    filter_user_id: Optional[int] = Query(None, alias="user_id", description="Lọc user_id cho snapshot ban đầu"),
):
    """
    Kênh WebSocket realtime toàn diện cho giao diện Admin:
    - Tự động xác thực qua Cookie HttpOnly (`access_token`), Query `token`/`access_token`, hoặc Bearer Header.
    - Chỉ cho phép tài khoản có quyền khu vực quản trị.
    - Đẩy sự kiện `ADMIN_DATA_CHANGED` kèm `scope` & `scopes` ngay khi bất kỳ phân hệ nào phát sinh dữ liệu mới
      (kể cả từ Mobile, AI Agent, Background Scheduler hay worker khác).
    - Hỗ trợ các lệnh từ client: `ping`/`heartbeat`, `subscribe`, `refresh`/`snapshot`.
    """
    try:
        admin_ctx = authenticate_admin_websocket(websocket, token=token, access_token=access_token)
    except Exception as exc:
        await websocket.accept()
        await websocket.send_text(
            json.dumps({"event": "ERROR", "message": f"Xác thực thất bại: {exc}"}, ensure_ascii=False)
        )
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    parsed_scopes = _parse_scope_param(scopes)
    can_read_dashboard = bool(
        admin_ctx.get("is_admin") or "admin_dashboard:read" in (admin_ctx.get("permissions") or [])
    )

    await ws_manager.connect_admin(websocket, scopes=set(parsed_scopes) if parsed_scopes else None)
    try:
        await websocket.send_text(
            json.dumps(
                {
                    "event": "CONNECTED",
                    "data": {
                        "user_id": admin_ctx["user_id"],
                        "role": admin_ctx["role"],
                        "scopes": parsed_scopes or ["all"],
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                },
                ensure_ascii=False,
            )
        )

        if initial and can_read_dashboard:
            try:
                snap = await asyncio.to_thread(
                    _compute_dashboard_snapshot, period_type, date_from, date_to, filter_user_id
                )
                await websocket.send_text(
                    json.dumps(
                        {
                            "event": "ADMIN_DASHBOARD_SNAPSHOT",
                            "data": snap,
                            "timestamp": datetime.utcnow().isoformat(),
                        },
                        ensure_ascii=False,
                    )
                )
            except Exception:
                pass

        while True:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
            except asyncio.TimeoutError:
                # Server keepalive định kỳ giúp Nginx / Cloudflare / trình duyệt không ngắt kết nối nhàn rỗi
                await websocket.send_text(
                    json.dumps({"event": "heartbeat", "timestamp": datetime.utcnow().isoformat()})
                )
                continue

            if not raw:
                continue

            msg = {}
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    msg = parsed
                    action = str(parsed.get("action", "")).strip().lower()
                else:
                    action = str(parsed).strip().lower()
            except Exception:
                action = raw.strip().lower()

            if action in ("ping", "heartbeat"):
                await websocket.send_text(
                    json.dumps({"event": "pong", "timestamp": datetime.utcnow().isoformat()})
                )
            elif action == "subscribe":
                req_scopes = msg.get("scopes")
                if isinstance(req_scopes, str):
                    new_scopes = _parse_scope_param(req_scopes)
                elif isinstance(req_scopes, list):
                    new_scopes = [str(s).strip().lower() for s in req_scopes if str(s).strip()]
                else:
                    new_scopes = None
                ws_manager.update_admin_scopes(websocket, new_scopes)
                await websocket.send_text(
                    json.dumps(
                        {
                            "event": "SUBSCRIBED",
                            "data": {"scopes": new_scopes or ["all"], "timestamp": datetime.utcnow().isoformat()},
                        },
                        ensure_ascii=False,
                    )
                )
            elif action in ("refresh", "snapshot"):
                if not can_read_dashboard:
                    await websocket.send_text(
                        json.dumps(
                            {"event": "ERROR", "message": "Bạn không có quyền admin_dashboard:read"},
                            ensure_ascii=False,
                        )
                    )
                    continue
                req_period = msg.get("period_type") or period_type
                req_from = msg.get("from") or date_from
                req_to = msg.get("to") or date_to
                req_uid = msg.get("user_id") if msg.get("user_id") is not None else filter_user_id
                snap = await asyncio.to_thread(_compute_dashboard_snapshot, req_period, req_from, req_to, req_uid)
                await websocket.send_text(
                    json.dumps(
                        {
                            "event": "ADMIN_DASHBOARD_SNAPSHOT",
                            "data": snap,
                            "timestamp": datetime.utcnow().isoformat(),
                        },
                        ensure_ascii=False,
                    )
                )
    except WebSocketDisconnect:
        ws_manager.disconnect_admin(websocket)
    except Exception:
        ws_manager.disconnect_admin(websocket)


@realtime_admin_router.get(
    "/stream",
    summary="Luồng Server-Sent Events (SSE) realtime cho toàn bộ trang Admin",
    description=(
        "Kênh dự phòng / thay thế cho WebSocket `/api/v1/ws/admin` trên trình duyệt dùng `EventSource` "
        "(hỗ trợ sẵn HttpOnly cookie, HTTP/2, tự kết nối lại)."
    ),
    dependencies=[Depends(require_permission("admin_dashboard:read"))],
)
async def admin_realtime_sse(
    request: Request,
    scopes: Optional[str] = Query(None, description="Các phân hệ cần theo dõi, phân tách bởi dấu phẩy"),
    current_admin: dict = Depends(authenticate_user),
):
    parsed_scopes = _parse_scope_param(scopes)
    queue = ws_manager.subscribe_admin_sse(parsed_scopes)

    async def event_generator():
        try:
            connected_payload = json.dumps(
                {
                    "event": "CONNECTED",
                    "data": {
                        "user_id": int(current_admin["sub"]),
                        "scopes": parsed_scopes or ["all"],
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                },
                ensure_ascii=False,
            )
            yield f"event: CONNECTED\ndata: {connected_payload}\n\n"

            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    ev_name = payload.get("event", "ADMIN_DATA_CHANGED")
                    data_str = json.dumps(payload, ensure_ascii=False)
                    yield f"event: {ev_name}\ndata: {data_str}\n\n"
                except asyncio.TimeoutError:
                    yield f": keepalive {datetime.utcnow().isoformat()}\n\n"
        finally:
            ws_manager.unsubscribe_admin_sse(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
