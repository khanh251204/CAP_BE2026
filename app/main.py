import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from fastapi.exceptions import RequestValidationError
logger = logging.getLogger(__name__)

from app.configs.database import auth_db, check_db_health
from app.configs.settings import settings
from app.middlewares.system_log_middleware import SystemLogMiddleware
from app.middlewares.security_middleware import (
    HTTPSRedirectMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.services.closing_scheduler import ClosingScheduler
from app.services.data_lake_service import DataLakeService
from app.services.notification_cleanup_service import NotificationCleanupScheduler
from app.services.token_cleanup_service import TokenCleanupScheduler
from app.services.inactivity_reminder_service import InactivityReminderScheduler
from app.services.debt_reminder_service import DebtReminderScheduler

# Core routers
from app.api.stt import router as stt_router
from app.routes import inventory_route
from app.routes.auth_route import router as auth_router, me_router
from app.routes.closing_route import router as closing_router
from app.routes.customer_route import customer_router
from app.routes.debt_route import debt_router
from app.routes.groq_route import router as groq_router
from app.routes.notification_route import router as notification_router
from app.routes.product_route import router as product_router
from app.routes.report_route import router as report_router
from app.routes.supplier_route import supplier_router
from app.routes.transaction_route import transaction_router

# Admin routers
from app.routes.admin_dashboard_route import (
    router as admin_dashboard_router,
    ws_admin_router,
    realtime_admin_router,
)
from app.routes.admin_dataset_route import router as admin_dataset_router
from app.routes.admin_product_route import router as admin_product_router
from app.routes.admin_transaction_route import router as admin_transaction_router
from app.routes.admin_user_route import router as admin_user_router
from app.routes.admin_voice_route import router as admin_voice_router
from app.routes.admin_system_log_route import router as admin_system_log_router
from app.routes.admin_rbac_route import router as admin_rbac_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Xác thực kết nối DB (SELECT 1 ping), không chạy DDL lock trong lifespan đa tiến trình
    auth_db()

    # 1b. Quy tắc chốt sổ: chặn ghi giao dịch mới vào kỳ đã chốt (mọi luồng: API, MCP, admin)
    from app.services.closing.closing_guard import install_transaction_guard
    install_transaction_guard()

    # 1c. Đồng bộ danh mục quyền (app/configs/permissions.py) vào DB: thêm quyền/role còn thiếu,
    #     không ghi đè các chỉnh sửa ma trận quyền của Admin. Nhiều worker chạy song song vẫn an toàn
    #     (worker thua bị lỗi unique sẽ bỏ qua vì worker kia đã đồng bộ).
    try:
        from app.configs.database import SessionLocal
        from app.services.permission_service import PermissionService
        with SessionLocal() as rbac_db:
            rbac_summary = PermissionService.sync_catalog(rbac_db)
        if any(rbac_summary.values()):
            logger.info(f"[RBAC] Đồng bộ danh mục quyền: {rbac_summary}")
    except Exception as e:
        logger.warning(f"[RBAC] Bỏ qua đồng bộ danh mục quyền: {e}")

    # 1d. Warm-up Groq: mở sẵn kết nối TLS để request AI đầu tiên không chịu thêm độ trễ bắt tay.
    #     Chạy nền, lỗi (thiếu key, mất mạng) chỉ bỏ qua.
    def _warmup_groq():
        try:
            from app.ai.llm.groq_client_pool import get_groq_pool
            get_groq_pool().call(lambda c: c.models.list())
        except Exception as e:
            logger.info(f"[Groq] Bỏ qua warm-up: {e}")
    import threading
    threading.Thread(target=_warmup_groq, daemon=True).start()

    # 2. Khởi động Closing Scheduler
    try:
        ClosingScheduler.start()
    except Exception as e:
        logger.error(f"[Scheduler] Start error: {e}")

    # 3. Khởi tạo Data Lake storage
    try:
        DataLakeService.init_storage()
    except Exception as e:
        logger.error(f"[DataLake] Init error: {e}")

    # 4. Khởi động Notification Cleanup Scheduler (tự động dọn dẹp thông báo cũ)
    try:
        NotificationCleanupScheduler.start()
    except Exception as e:
        logger.error(f"[NotificationCleanupScheduler] Start error: {e}")

    # 5. Khởi động Token Cleanup Scheduler (tự động dọn dẹp refresh token hết hạn)
    try:
        TokenCleanupScheduler.start()
    except Exception as e:
        logger.error(f"[TokenCleanupScheduler] Start error: {e}")

    # 6. Khởi động Inactivity Reminder Scheduler (tự động nhắc nhở người dùng không vào app 7 ngày qua FCM)
    try:
        InactivityReminderScheduler.start()
    except Exception as e:
        logger.error(f"[InactivityReminderScheduler] Start error: {e}")

    # 7. Nhắc công nợ quá hạn mỗi ngày (DEBT_REMINDER)
    try:
        DebtReminderScheduler.start()
    except Exception as e:
        logger.error(f"[DebtReminderScheduler] Start error: {e}")

    # 8. Khởi động đồng bộ sự kiện Admin Realtime liên tiến trình (đa worker)
    try:
        from app.services.websocket_manager import ws_manager
        ws_manager.start_relay()
    except Exception as e:
        logger.error(f"[AdminRealtimeRelay] Start error: {e}")

    yield

    try:
        from app.services.websocket_manager import ws_manager
        ws_manager.stop_relay()
    except Exception:
        pass

    try:
        DebtReminderScheduler.stop()
    except Exception:
        pass

    try:
        ClosingScheduler.stop()
    except Exception:
        pass

    try:
        NotificationCleanupScheduler.stop()
    except Exception:
        pass

    try:
        TokenCleanupScheduler.stop()
    except Exception:
        pass

    try:
        InactivityReminderScheduler.stop()
    except Exception:
        pass


app = FastAPI(
    title="Expense Tracker API",
    version="1.0.0",
    lifespan=lifespan,
)


from app.services.error_handler_service import ErrorHandlerService

ErrorHandlerService.register_exception_handlers(app)


# =====================================================
# CORS (Cấu hình động từ biến môi trường CORS_ORIGINS)
# =====================================================

ORIGINS = settings.cors_origins_list
if settings.is_production:
    # Không bao giờ cho phép mọi origin khi dùng cookie đăng nhập (allow_credentials=True)
    if "*" in ORIGINS:
        logger.error("[Security] CORS_ORIGINS chứa '*' ở production — đã bỏ. Hãy khai báo đúng domain Web Admin.")
        ORIGINS = [o for o in ORIGINS if o != "*"]
    for o in ORIGINS:
        if o.startswith("http://") and "localhost" not in o and "127.0.0.1" not in o:
            logger.warning(f"[Security] CORS origin không dùng HTTPS ở production: {o}")

# Thứ tự middleware (thêm sau = bọc ngoài):
#   SystemLog -> [HTTPSRedirect] -> SecurityHeaders -> CORS -> RateLimit -> route
#   (CORS bọc ngoài RateLimit để response 429 vẫn có header CORS cho Web Admin đọc được)
app.add_middleware(RateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization", "Content-Type", "Accept", "Accept-Language", "X-Requested-With",
        "X-Device-Id", "X-Device-Name", "X-Device", "ngrok-skip-browser-warning",
    ],
    expose_headers=["Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining", "Content-Disposition"],
    max_age=600,
)

app.add_middleware(SecurityHeadersMiddleware)

if os.getenv("FORCE_HTTPS", "false").strip().lower() in ("1", "true", "yes", "on"):
    app.add_middleware(HTTPSRedirectMiddleware)

_allowed_hosts = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()]
if _allowed_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts)

app.add_middleware(SystemLogMiddleware)


# =====================================================
# CORE ROUTERS
# =====================================================

CORE_ROUTERS = [
    transaction_router,
    inventory_route.router,
    notification_router,
    auth_router,
    me_router,
    product_router,
    groq_router,
    debt_router,
    customer_router,
    supplier_router,
    report_router,
    closing_router,
    stt_router,
]


# =====================================================
# ADMIN ROUTERS
# =====================================================

ADMIN_ROUTERS = [
    admin_dashboard_router,
    ws_admin_router,
    realtime_admin_router,
    admin_dataset_router,
    admin_product_router,
    admin_transaction_router,
    admin_user_router,
    admin_voice_router,
    admin_system_log_router,
    admin_rbac_router,
]


for router in CORE_ROUTERS:
    app.include_router(router, prefix="/api/v1")


for router in ADMIN_ROUTERS:
    app.include_router(router, prefix="/api/v1")


# =====================================================
# SYSTEM & HEALTH PROBES
# =====================================================

@app.get("/health", tags=["Health"])
def health_check():
    """
    Liveness & Readiness probe cho Docker / Kubernetes.
    Ping SELECT 1 kiểm tra tình trạng kết nối Database.
    """
    if not check_db_health():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "database": "disconnected"
            }
        )
    return {
        "status": "healthy",
        "database": "connected"
    }


# =====================================================
# ROOT / WEB
# Đặt WEB_DIST_DIR thì "/" là bản web của app mobile, cùng địa chỉ với API (/api/v1).
# Mount đặt sau cùng nên mọi route API ở trên vẫn được khớp trước.
# =====================================================

# Header mặc định (SecurityHeadersMiddleware) chặn micro; trang web cần micro để ghi âm giọng nói
WEB_PERMISSIONS_POLICY = "camera=(), microphone=(self), geolocation=(), payment=()"


class WebAppFiles(StaticFiles):
    """File tĩnh của bản web. Đường dẫn không có file (vd. tải lại trang) trả index.html."""

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            rel = path.replace("\\", "/")
            if exc.status_code != 404 or rel == "api" or rel.startswith("api/"):
                raise
            response = await super().get_response("index.html", scope)
        response.headers["Permissions-Policy"] = WEB_PERMISSIONS_POLICY
        return response


_web_dir = Path(settings.WEB_DIST_DIR) if settings.WEB_DIST_DIR else None

if _web_dir and (_web_dir / "index.html").is_file():
    app.mount("/", WebAppFiles(directory=_web_dir, html=True), name="web")
    logger.info("[Web] Phục vụ bản web tại / từ %s", _web_dir)
else:
    if _web_dir:
        logger.warning("[Web] WEB_DIST_DIR=%s không có index.html, bỏ qua", _web_dir)

    @app.get("/")
    def root():
        return {
            "message": "Expense Tracker Backend is Running!"
        }