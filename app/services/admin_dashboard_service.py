"""
Admin Dashboard — Service Layer (v1)

Thực hiện các truy vấn tổng hợp cho Admin Dashboard v1 (bao phủ đúng 8 phân hệ Admin v1):
- System KPIs: Users (total / active / locked / unverified), Products (total / active),
  Transactions (total / VOICE / MANUAL), Voice AI, RBAC Roles, SystemLog ERROR 24h.
- Voice AI Processing & Voice Processing Trend theo kỳ lọc.
- User & Transaction Activity & Activity Trend theo kỳ lọc.
- Dataset / Data Lake Summary (Raw, Processed, Dataset, UserCorrection thật).
- Recent System Activity hợp nhất đa phân hệ (VOICE, TRANSACTION, USER).
- System Health Check (API, Database, GroqClientPool / Gemini).
"""
import os
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Any

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, case, or_, text

from app.models.product_model import Product
from app.models.role_permission_model import Role
from app.models.system_log_model import SystemLog
from app.models.transaction_model import Transaction
from app.models.user_correction_model import UserCorrection
from app.models.user_lock_history_model import UserLockHistory
from app.models.user_model import User
from app.models.voice_record_model import VoiceRecord
from app.services.period_service import PeriodService


class AdminDashboardService:

    @classmethod
    def _validate_date_range(cls, from_date: Optional[str], to_date: Optional[str]) -> None:
        if from_date and to_date:
            try:
                dt_from = datetime.fromisoformat(from_date.strip())
                dt_to = datetime.fromisoformat(to_date.strip())
                if dt_from > dt_to:
                    raise HTTPException(
                        status_code=422,
                        detail="Ngày bắt đầu (from) không được lớn hơn ngày kết thúc (to)",
                    )
            except ValueError:
                # Nếu format không chuẩn ISO, PeriodService sẽ xử lý parse
                pass

    @classmethod
    def _build_activity_trend(
        cls,
        db: Session,
        start_dt: datetime,
        end_dt: datetime,
        user_id: Optional[int] = None,
        vr_daily_map: Optional[Dict[Any, int]] = None,
    ) -> List[Dict[str, Any]]:
        u_date_col = func.date(User.created_at)
        u_trend_q = db.query(u_date_col, func.count(User.user_id)).filter(
            User.created_at >= start_dt, User.created_at <= end_dt
        )
        if user_id is not None:
            u_trend_q = u_trend_q.filter(User.user_id == user_id)
        u_trend_map = {str(k): int(v or 0) for k, v in u_trend_q.group_by(u_date_col).all() if k is not None}

        tx_date_col = func.date(Transaction.created_at)
        tx_trend_q = db.query(tx_date_col, func.count(Transaction.transaction_id)).filter(
            Transaction.created_at >= start_dt, Transaction.created_at <= end_dt
        )
        if user_id is not None:
            tx_trend_q = tx_trend_q.filter(Transaction.user_id == user_id)
        tx_trend_map = {str(k): int(v or 0) for k, v in tx_trend_q.group_by(tx_date_col).all() if k is not None}

        if vr_daily_map is None:
            vr_date_col = func.date(VoiceRecord.created_at)
            vr_q = db.query(vr_date_col, func.count(VoiceRecord.voice_id)).filter(
                VoiceRecord.created_at >= start_dt, VoiceRecord.created_at <= end_dt
            )
            if user_id is not None:
                vr_q = vr_q.filter(VoiceRecord.user_id == user_id)
            vr_map_str = {str(k): int(v or 0) for k, v in vr_q.group_by(vr_date_col).all() if k is not None}
        else:
            vr_map_str = {str(k): int(v or 0) for k, v in vr_daily_map.items() if k is not None}

        all_trend_dates = sorted(set(u_trend_map.keys()) | set(tx_trend_map.keys()) | set(vr_map_str.keys()))
        return [
            {
                "date": d,
                "new_users": int(u_trend_map.get(d, 0)),
                "transactions": int(tx_trend_map.get(d, 0)),
                "voice_processing": int(vr_map_str.get(d, 0)),
            }
            for d in all_trend_dates
        ]

    @classmethod
    def _build_recent_activity(
        cls,
        db: Session,
        user_id: Optional[int] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        events: List[tuple[datetime, Dict[str, Any]]] = []

        # 1. Hoạt động xử lý giọng nói (VOICE)
        vr_q = db.query(VoiceRecord)
        if user_id is not None:
            vr_q = vr_q.filter(VoiceRecord.user_id == user_id)
        for r in vr_q.order_by(VoiceRecord.created_at.desc(), VoiceRecord.voice_id.desc()).limit(limit).all():
            ts = r.created_at or datetime.min
            events.append((
                ts,
                {
                    "id": int(r.voice_id),
                    "timestamp": r.created_at.isoformat() if r.created_at else None,
                    "module": "VOICE",
                    "action": f"PROCESS_{r.intent.upper()}" if r.intent else "PROCESS",
                    "status": r.status or "SUCCESS",
                    "description": r.transcript[:100] if r.transcript else None,
                },
            ))

        # 2. Hoạt động giao dịch nhập tay / form-drafts / giọng nói (TRANSACTION)
        tx_q = db.query(Transaction)
        if user_id is not None:
            tx_q = tx_q.filter(Transaction.user_id == user_id)
        for tx in tx_q.order_by(Transaction.created_at.desc(), Transaction.transaction_id.desc()).limit(limit).all():
            ts = tx.created_at or datetime.min
            method = str(tx.input_method or "MANUAL").upper()
            desc = (tx.input_text or tx.note or f"Giao dịch #{tx.transaction_id}")[:100]
            events.append((
                ts,
                {
                    "id": int(tx.transaction_id),
                    "timestamp": tx.created_at.isoformat() if tx.created_at else None,
                    "module": "TRANSACTION",
                    "action": f"CREATE_{method}",
                    "status": "SUCCESS",
                    "description": desc,
                },
            ))

        # 3. Hoạt động tài khoản mới & khóa/mở khóa người dùng (USER)
        u_q = db.query(User)
        if user_id is not None:
            u_q = u_q.filter(User.user_id == user_id)
        for u in u_q.order_by(User.created_at.desc(), User.user_id.desc()).limit(limit).all():
            if not u.created_at:
                continue
            events.append((
                u.created_at,
                {
                    "id": int(u.user_id),
                    "timestamp": u.created_at.isoformat(),
                    "module": "USER",
                    "action": "REGISTER_USER",
                    "status": "SUCCESS",
                    "description": (u.full_name or u.email or f"User #{u.user_id}")[:100],
                },
            ))

        lock_q = db.query(UserLockHistory)
        if user_id is not None:
            lock_q = lock_q.filter(UserLockHistory.user_id == user_id)
        for lk in lock_q.order_by(UserLockHistory.created_at.desc(), UserLockHistory.id.desc()).limit(limit).all():
            ts = lk.created_at or datetime.min
            events.append((
                ts,
                {
                    "id": int(lk.id),
                    "timestamp": lk.created_at.isoformat() if lk.created_at else None,
                    "module": "USER",
                    "action": f"ACCOUNT_{str(lk.action or 'LOCK').upper()}",
                    "status": "WARNING" if str(lk.action or "").upper() == "LOCK" else "SUCCESS",
                    "description": (lk.reason or lk.reason_code or f"User #{lk.user_id}")[:100],
                },
            ))

        events.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in events[:limit]]

    @classmethod
    def _check_ai_service_health(cls) -> str:
        try:
            from app.ai.llm.groq_client_pool import get_groq_api_keys, get_groq_pool
            groq_keys = get_groq_api_keys()
            if groq_keys:
                if get_groq_pool().seconds_until_available() > 0 and not os.getenv("GEMINI_API_KEY"):
                    return "degraded"
                return "healthy"
        except Exception:
            if os.getenv("GROQ_API_KEY"):
                return "healthy"
        if os.getenv("GEMINI_API_KEY"):
            return "healthy"
        return "degraded"

    @classmethod
    def get_dashboard(
        cls,
        db: Session,
        period_type: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        cls._validate_date_range(from_date, to_date)

        period = PeriodService.resolve_period(
            period_type=period_type,
            from_date=from_date,
            to_date=to_date,
        )
        start_dt = period["start_datetime"]
        end_dt = period["end_datetime"]
        now_utc = datetime.utcnow()

        # ========================================
        # 1. SYSTEM KPIS (Toàn thời gian — khớp chuẩn 8 phân hệ Admin v1)
        # ========================================
        user_stats = db.query(
            func.count(User.user_id).label("total"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (User.is_verified.is_(True))
                            & or_(User.lock_until.is_(None), User.lock_until <= now_utc),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("active"),
            func.coalesce(
                func.sum(case((User.lock_until > now_utc, 1), else_=0)),
                0,
            ).label("locked"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            or_(User.is_verified.is_(False), User.is_verified.is_(None))
                            & or_(User.lock_until.is_(None), User.lock_until <= now_utc),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("unverified"),
        ).first()

        prod_stats = db.query(
            func.count(Product.product_id).label("total"),
            func.coalesce(func.sum(case((Product.is_active.is_(True), 1), else_=0)), 0).label("active"),
        ).first()

        tx_stats = db.query(
            func.count(Transaction.transaction_id).label("total"),
            func.coalesce(func.sum(case((func.upper(Transaction.input_method) == "VOICE", 1), else_=0)), 0).label("voice"),
            func.coalesce(func.sum(case((func.upper(Transaction.input_method) == "MANUAL", 1), else_=0)), 0).label("manual"),
        ).first()

        voice_all = db.query(
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(
                func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)),
                0,
            ).label("pending_review"),
        ).first()

        total_roles = db.query(func.count(Role.role_id)).scalar() or 0
        since_24h = datetime.now() - timedelta(hours=24)
        error_logs_24h = (
            db.query(func.count(SystemLog.id))
            .filter(func.upper(SystemLog.level) == "ERROR", SystemLog.created_at >= since_24h)
            .scalar()
            or 0
        )

        total_users = int(user_stats.total or 0) if user_stats else 0
        total_tx = int(tx_stats.total or 0) if tx_stats else 0

        system_kpis = {
            "total_users": total_users,
            "active_users": int(user_stats.active or 0) if user_stats else 0,
            "locked_users": int(user_stats.locked or 0) if user_stats else 0,
            "unverified_users": int(user_stats.unverified or 0) if user_stats else 0,
            "total_products": int(prod_stats.total or 0) if prod_stats else 0,
            "active_products": int(prod_stats.active or 0) if prod_stats else 0,
            "total_transactions": total_tx,
            "voice_transactions": int(tx_stats.voice or 0) if tx_stats else 0,
            "manual_transactions": int(tx_stats.manual or 0) if tx_stats else 0,
            "total_voice_processing": int(voice_all.total or 0) if voice_all else 0,
            "successful_voice_processing": int(voice_all.success or 0) if voice_all else 0,
            "failed_voice_processing": int(voice_all.failed or 0) if voice_all else 0,
            "pending_review_voice_processing": int(voice_all.pending_review or 0) if voice_all else 0,
            "total_roles": int(total_roles),
            "error_logs_24h": int(error_logs_24h),
        }

        # ========================================
        # 2. VOICE AI PROCESSING (Theo kỳ lọc)
        # ========================================
        voice_p_query = db.query(
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(
                func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)),
                0,
            ).label("pending_review"),
        ).filter(VoiceRecord.created_at >= start_dt, VoiceRecord.created_at <= end_dt)

        if user_id is not None:
            voice_p_query = voice_p_query.filter(VoiceRecord.user_id == user_id)

        voice_p_res = voice_p_query.first()
        voice_processing_summary = {
            "total": int(voice_p_res.total or 0) if voice_p_res else 0,
            "success": int(voice_p_res.success or 0) if voice_p_res else 0,
            "failed": int(voice_p_res.failed or 0) if voice_p_res else 0,
            "pending_review": int(voice_p_res.pending_review or 0) if voice_p_res else 0,
        }

        vr_date_col = func.date(VoiceRecord.created_at)
        vr_trend_query = db.query(
            vr_date_col.label("v_date"),
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(
                func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)),
                0,
            ).label("pending_review"),
        ).filter(VoiceRecord.created_at >= start_dt, VoiceRecord.created_at <= end_dt)

        if user_id is not None:
            vr_trend_query = vr_trend_query.filter(VoiceRecord.user_id == user_id)

        vr_trend_rows = vr_trend_query.group_by(vr_date_col).order_by(vr_date_col.asc()).all()
        voice_processing_trend = [
            {
                "date": str(row[0]),
                "total": int(row[1] or 0),
                "success": int(row[2] or 0),
                "failed": int(row[3] or 0),
                "pending_review": int(row[4] or 0),
            }
            for row in vr_trend_rows
            if row[0] is not None
        ]

        # ========================================
        # 3. USER & TRANSACTION ACTIVITY (Theo kỳ lọc)
        # ========================================
        u_period_q = db.query(func.count(User.user_id)).filter(
            User.created_at >= start_dt, User.created_at <= end_dt
        )
        if user_id is not None:
            u_period_q = u_period_q.filter(User.user_id == user_id)
        new_users = u_period_q.scalar() or 0

        tx_period_q = db.query(func.count(Transaction.transaction_id)).filter(
            Transaction.created_at >= start_dt, Transaction.created_at <= end_dt
        )
        if user_id is not None:
            tx_period_q = tx_period_q.filter(Transaction.user_id == user_id)
        period_tx = tx_period_q.scalar() or 0

        activity_summary = {
            "new_users": int(new_users),
            "transactions": int(period_tx),
            "voice_processing": int(voice_processing_summary["total"]),
        }

        vr_daily_map = {row[0]: int(row[1] or 0) for row in vr_trend_rows if row[0] is not None}
        activity_trend = cls._build_activity_trend(
            db=db,
            start_dt=start_dt,
            end_dt=end_dt,
            user_id=user_id,
            vr_daily_map=vr_daily_map,
        )

        # ========================================
        # 4. DATASET / DATA LAKE SUMMARY (Đồng bộ 100% với trang Admin Dataset)
        # ========================================
        ds_stats = db.query(
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((VoiceRecord.audio_path.isnot(None), 1), else_=0)), 0).label("raw"),
            func.coalesce(
                func.sum(
                    case(
                        (or_(VoiceRecord.transcript.isnot(None), VoiceRecord.llm_output.isnot(None)), 1),
                        else_=0,
                    )
                ),
                0,
            ).label("processed"),
            func.coalesce(
                func.sum(
                    case(
                        ((VoiceRecord.transcript.isnot(None)) & (func.upper(VoiceRecord.status) == "SUCCESS"), 1),
                        else_=0,
                    )
                ),
                0,
            ).label("dataset"),
        ).first()

        corrections_count = db.query(
            func.count(func.distinct(func.coalesce(UserCorrection.voice_record_id, UserCorrection.id)))
        ).scalar() or 0

        dataset_summary = {
            "voice_records": int(ds_stats.total or 0) if ds_stats else 0,
            "raw_records": int(ds_stats.raw or 0) if ds_stats else 0,
            "processed_records": int(ds_stats.processed or 0) if ds_stats else 0,
            "dataset_records": int(ds_stats.dataset or 0) if ds_stats else 0,
            "corrections": int(corrections_count),
            "evaluation_records": None,
        }

        # ========================================
        # 5. RECENT SYSTEM ACTIVITY (VOICE + TRANSACTION + USER)
        # ========================================
        recent_activity = cls._build_recent_activity(db=db, user_id=user_id, limit=10)

        # ========================================
        # 6. SYSTEM HEALTH
        # ========================================
        db_status = "healthy"
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            db_status = "unhealthy"

        system_health = {
            "api": "healthy",
            "database": db_status,
            "ai_service": cls._check_ai_service_health(),
        }

        return {
            "period": {
                "period_type": period["period_type"],
                "start": period["start_datetime"].isoformat(),
                "end": period["end_datetime"].isoformat(),
            },
            "system": system_kpis,
            "voice_processing": voice_processing_summary,
            "voice_processing_trend": voice_processing_trend,
            "activity": activity_summary,
            "activity_trend": activity_trend,
            "dataset": dataset_summary,
            "recent_activity": recent_activity,
            "system_health": system_health,
            "summary": {
                "user_count": total_users,
                "transaction_count": total_tx,
                "voice_processing_count": int(system_kpis["total_voice_processing"]),
                "product_count": int(system_kpis["total_products"]),
                "error_logs_24h": int(system_kpis["error_logs_24h"]),
            },
        }

    # ========================================
    # Trends & Backward Compatibility Methods
    # ========================================
    @classmethod
    def get_summary(
        cls,
        db: Session,
        period_type: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return cls.get_dashboard(db=db, period_type=period_type, from_date=from_date, to_date=to_date, user_id=user_id)

    @classmethod
    def get_trends(
        cls,
        db: Session,
        period_type: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        cls._validate_date_range(from_date, to_date)
        period = PeriodService.resolve_period(
            period_type=period_type,
            from_date=from_date,
            to_date=to_date,
        )
        return cls._build_activity_trend(
            db=db,
            start_dt=period["start_datetime"],
            end_dt=period["end_datetime"],
            user_id=user_id,
        )

    @classmethod
    def get_top_products(cls, db: Session) -> List[Dict[str, Any]]:
        return []

    @classmethod
    def get_expense_categories(cls, db: Session) -> List[Dict[str, Any]]:
        return []
