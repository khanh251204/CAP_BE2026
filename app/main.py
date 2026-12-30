import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.websockets import WebSocketClose

from fastapi.exceptions import RequestValidationError
logger = logging.getLogger(__name__)

from app.configs.database import auth_db, check_db_health
from app.configs.settings import settings
from app.middlewares.security_middleware import RateLimitMiddleware, SecurityHeadersMiddleware
from app.middlewares.system_log_middleware import SystemLogMiddleware
from app.services.closing_scheduler import ClosingScheduler
from app.services.data_lake_service import DataLakeService
from app.services.notification_cleanup_service import NotificationCleanupScheduler
from app.services.token_cleanup_service import TokenCleanupScheduler
from app.services.data_retention_service import DataRetentionScheduler
from app.services.inactivity_reminder_service import InactivityReminderScheduler
from app.services.debt_reminder_service import DebtReminderScheduler
from app.services.ai_subscription_email_service import AiSubscriptionReminderScheduler
from app.services.voice_record_service import PendingVoiceCleanupScheduler
from app.services.voice_upload_queue import VoiceUploadWorker

# Core routers
from app.api.stt import router as stt_router
from app.routes import inventory_route
from app.routes.auth_route import router as auth_router, me_router
from app.routes.bom_route import bom_router
from app.routes.product_unit_route import product_unit_router
from app.routes.closing_route import router as closing_router
from app.routes.customer_route import customer_router
from app.routes.debt_route import debt_router
from app.routes.groq_route import router as groq_router
from app.routes.subscription_route import router as subscription_router
from app.routes.notification_route import router as notification_router
from app.routes.product_route import router as product_router
from app.routes.report_route import router as report_router
from app.routes.supplier_route import supplier_router
from app.routes.transaction_route import transaction_router

# Admin routers
from app.routes.admin_dashboard_route import router as admin_dashboard_router, ws_admin_router
from app.routes.admin_dataset_route import router as admin_dataset_router
from app.routes.admin_debt_route import router as admin_debt_router
from app.routes.admin_product_route import router as admin_product_router
from app.routes.admin_transaction_route import router as admin_transaction_router
from app.routes.admin_user_route import router as admin_user_router
from app.routes.admin_lookup_route import router as admin_lookup_router
from app.routes.admin_voice_route import router as admin_voice_router
from app.routes.admin_system_log_route import router as admin_system_log_router
from app.routes.admin_notification_route import router as admin_notification_router
from app.routes.admin_rbac_route import router as admin_rbac_router, ui_router as admin_rbac_ui_router
from app.routes.admin_closing_route import router as admin_closing_router
from app.routes.admin_audit_route import router as admin_audit_router
from app.routes.admin_ai_feature_route import router as admin_ai_feature_router
from app.routes.mobile_theme_route import mobile_theme_router, router as admin_mobile_theme_router
from app.routes.legal_route import legal_router, router as admin_legal_router
from app.routes.admin_email_route import router as admin_email_router
from app.routes.feedback_route import feedback_router, router as admin_feedback_router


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

    # 5b. Dọn Audit Log / system log theo thời gian giữ admin cài (Admin -> Giám sát & kiểm toán -> Cài đặt)
    try:
        DataRetentionScheduler.start()
    except Exception as e:
        logger.error(f"[DataRetentionScheduler] Start error: {e}")

    # 6. Khởi động Inactivity Reminder Scheduler (tự động nhắc nhở người dùng không vào app 7 ngày qua FCM)
    try:
        InactivityReminderScheduler.start()
    except Exception as e:
        logger.error(f"[InactivityReminderScheduler] Start error: {e}")

    # 6b. Nhắc công nợ quá hạn (mỗi ngày 1 lần, 9h–20h giờ VN; tắt bằng DEBT_REMINDER_ENABLED=false)
    try:
        DebtReminderScheduler.start()
    except Exception as e:
        logger.error(f"[DebtReminderScheduler] Start error: {e}")

    # 7. Khởi động AI Subscription Expiry Reminder Scheduler (nhắc email trước khi gói AI hết hạn 3 ngày)
    try:
        AiSubscriptionReminderScheduler.start()
    except Exception as e:
        logger.error(f"[AiSubscriptionReminderScheduler] Start error: {e}")

    # 7b. Tự đóng các Voice_Record kẹt PROCESSING quá 10 phút (khớp TTL Redis)
    try:
        PendingVoiceCleanupScheduler.start()
    except Exception as e:
        logger.error(f"[PendingVoiceCleanupScheduler] Start error: {e}")

    # 7c. Tải ghi âm đang chờ lên Cloudinary (gồm cả file còn lại từ lần chạy trước)
    try:
        VoiceUploadWorker.start()
    except Exception as e:
        logger.error(f"[VoiceQueue] Start error: {e}")

    # 8. Nạp sẵn model STT để câu nói đầu tiên không phải chờ
    try:
        from app.services.local_whisper_service import local_whisper_service
        local_whisper_service.preload_in_background()
    except Exception as e:
        logger.warning(f"[STT] Preload error: {e}")

    yield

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

    try:
        DebtReminderScheduler.stop()
    except Exception:
        pass

    try:
        AiSubscriptionReminderScheduler.stop()
    except Exception:
        pass

    try:
        PendingVoiceCleanupScheduler.stop()
    except Exception:
        pass

    VoiceUploadWorker.stop()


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

# Thêm sau = bọc ngoài: CORS bọc ngoài RateLimit để response 429 vẫn có header CORS cho Web Admin
app.add_middleware(RateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After", "Content-Disposition", "X-Exported-Count", "X-Audio-Count", "X-Export-History-Id"],
)

app.add_middleware(SecurityHeadersMiddleware)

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
    bom_router,
    product_unit_router,
    groq_router,
    subscription_router,
    debt_router,
    customer_router,
    supplier_router,
    report_router,
    closing_router,
    stt_router,
    mobile_theme_router,
    legal_router,
    feedback_router,
]


# =====================================================
# ADMIN ROUTERS
# =====================================================

ADMIN_ROUTERS = [
    admin_dashboard_router,
    ws_admin_router,
    admin_dataset_router,
    admin_debt_router,
    admin_product_router,
    admin_transaction_router,
    admin_user_router,
    admin_lookup_router,
    admin_voice_router,
    admin_system_log_router,
    admin_notification_router,
    admin_rbac_router,
    admin_rbac_ui_router,
    admin_closing_router,
    admin_audit_router,
    admin_ai_feature_router,
    admin_mobile_theme_router,
    admin_legal_router,
    admin_email_router,
    admin_feedback_router,
]


for router in CORE_ROUTERS:
    app.include_router(router, prefix="/api/v1.2")


for router in ADMIN_ROUTERS:
    app.include_router(router, prefix="/api/v1.2")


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
# Đặt WEB_DIST_DIR thì "/" là bản web của app mobile, cùng địa chỉ với API (/api/v1.2).
# Mount đặt sau cùng nên mọi route API ở trên vẫn được khớp trước.
# =====================================================

# Header mặc định (SecurityHeadersMiddleware) chặn micro; trang web cần micro để ghi âm giọng nói
WEB_PERMISSIONS_POLICY = "camera=(), microphone=(self), geolocation=(), payment=()"


class WebAppFiles(StaticFiles):
    """File tĩnh của bản web. Đường dẫn không có file (vd. tải lại trang) trả index.html."""

    async def __call__(self, scope, receive, send):
        # Websocket sai đường dẫn (vd. app cũ gọi /ws/closing) rơi vào mount "/": đóng như khi không có route
        if scope["type"] != "http":
            await WebSocketClose()(scope, receive, send)
            return
        # Mọi đường dẫn /api/... chưa khớp router nào ở trên phải trả 404 JSON chuẩn
        # (nếu để StaticFiles xử lý thì POST/PUT/DELETE sẽ bị trả nhầm 405 Method Not Allowed)
        raw_path = (scope.get("path") or "").lstrip("/")
        if raw_path == "api" or raw_path.startswith("api/"):
            await JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not Found"})(
                scope, receive, send
            )
            return
        await super().__call__(scope, receive, send)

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