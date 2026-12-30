import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from fastapi.exceptions import RequestValidationError
logger = logging.getLogger(__name__)

from app.configs.database import auth_db, check_db_health
from app.configs.settings import settings
from app.configs.api_prefix import API_PREFIX, LEGACY_API_PREFIX
from app.middlewares.system_log_middleware import SystemLogMiddleware
from app.web_app import mount_web
from app.services.closing_scheduler import ClosingScheduler
from app.services.data_lake_service import DataLakeService
from app.services.chat_media import sweep_forever
from app.services.notification_cleanup_service import NotificationCleanupScheduler
from app.services.token_cleanup_service import TokenCleanupScheduler
from app.services.data_retention_service import DataRetentionScheduler
from app.services.inactivity_reminder_service import InactivityReminderScheduler

# Core routers
from app.api.stt import router as stt_router
from app.routes import inventory_route
from app.routes.auth_route import router as auth_router, me_router
from app.routes.bank_account_route import bank_account_router
from app.routes.data_consent_route import data_consent_router
from app.routes.invoice_check_route import invoice_check_router
from app.routes.store_member_route import membership_router, store_owner_router
from app.routes.chat_route import chat_router
from app.routes.feedback_route import feedback_router, router as admin_feedback_router
from app.routes.bom_route import bom_router
from app.routes.product_unit_route import product_unit_router
from app.routes.closing_route import router as closing_router
from app.routes.customer_route import customer_router
from app.routes.debt_route import debt_router
from app.routes.groq_route import router as groq_router
from app.routes.notification_route import router as notification_router
from app.routes.ocr_route import router as ocr_router
from app.routes.product_route import router as product_router
from app.routes.report_route import router as report_router
from app.routes.revenue_book_route import revenue_book_router
from app.routes.supplier_route import supplier_router
from app.routes.transaction_route import transaction_router

# Admin routers
from app.routes.admin_dashboard_route import router as admin_dashboard_router
from app.routes.admin_dataset_route import router as admin_dataset_router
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
from app.routes.subscription_route import router as subscription_router
from app.routes.admin_shop_route import router as admin_shop_router
from app.routes.mobile_theme_route import mobile_theme_router, router as admin_mobile_theme_router
from app.routes.legal_route import legal_router, router as admin_legal_router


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

    # 1d. Nạp sẵn model nhận giọng nói
    from app.ai.stt.zipformer_service import zipformer_service
    zipformer_service.preload_in_background()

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

    # 7. Xóa ảnh, video chat đã quá hạn giữ trên máy chủ
    chat_sweeper = asyncio.create_task(sweep_forever())

    yield

    chat_sweeper.cancel()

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

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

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
    bank_account_router,
    data_consent_router,
    invoice_check_router,
    store_owner_router,
    membership_router,
    chat_router,
    feedback_router,
    bom_router,
    product_unit_router,
    groq_router,
    ocr_router,
    debt_router,
    customer_router,
    supplier_router,
    report_router,
    revenue_book_router,
    closing_router,
    stt_router,
    mobile_theme_router,
    legal_router,
    subscription_router,
]


# =====================================================
# ADMIN ROUTERS
# =====================================================

ADMIN_ROUTERS = [
    admin_dashboard_router,
    admin_dataset_router,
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
    admin_shop_router,
    admin_mobile_theme_router,
    admin_legal_router,
    admin_feedback_router,
]


for router in CORE_ROUTERS + ADMIN_ROUTERS:
    app.include_router(router, prefix=API_PREFIX)


for router in CORE_ROUTERS + ADMIN_ROUTERS:
    app.include_router(router, prefix=LEGACY_API_PREFIX, include_in_schema=False)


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
# ROOT / WEB (đặt sau cùng)
# =====================================================

mount_web(app, settings.WEB_DIST_DIR)
