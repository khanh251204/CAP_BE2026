"""
Admin Dashboard — Service Layer

Thực hiện các truy vấn aggregation trực tiếp trên Database cho Admin Dashboard:
- System KPIs (người dùng, giao dịch, xử lý giọng nói)
- Voice AI Processing & Voice Processing Trend
- User & Transaction Activity & Activity Trend
- Dataset / Data Lake Summary
- Recent System Activity
- System Health Check
"""
import os
from datetime import datetime
from typing import Optional, Dict, List, Any
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func, case, or_, text

from app.models.user_model import User
from app.models.transaction_model import Transaction
from app.models.voice_record_model import VoiceRecord
from app.services.period_service import PeriodService
from app.utils.voice_timing import live_stt_ms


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
                        detail="Ngày bắt đầu (from) không được lớn hơn ngày kết thúc (to)"
                    )
            except ValueError:
                # Nếu format không chuẩn ISO, PeriodService sẽ xử lý parse
                pass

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
            to_date=to_date
        )
        start_dt = period["start_datetime"]
        end_dt = period["end_datetime"]

        # ========================================
        # 1. SYSTEM KPIS (Toàn thời gian)
        # ========================================
        total_users = db.query(func.count(User.user_id)).scalar() or 0
        active_users = db.query(func.count(User.user_id)).filter(
            User.is_verified.is_(True),
            or_(User.lock_until.is_(None), User.lock_until <= func.now())
        ).scalar() or 0

        total_tx = db.query(func.count(Transaction.transaction_id)).scalar() or 0

        voice_all = db.query(
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)), 0).label("pending_review")
        ).first()

        system_kpis = {
            "total_users": int(total_users),
            "active_users": int(active_users),
            "total_transactions": int(total_tx),
            "total_voice_processing": int(voice_all.total or 0) if voice_all else 0,
            "successful_voice_processing": int(voice_all.success or 0) if voice_all else 0,
            "failed_voice_processing": int(voice_all.failed or 0) if voice_all else 0,
            "pending_review_voice_processing": int(voice_all.pending_review or 0) if voice_all else 0,
        }

        # ========================================
        # 2. VOICE AI PROCESSING (Theo kỳ lọc)
        # ========================================
        voice_p_query = db.query(
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)), 0).label("pending_review")
        ).filter(VoiceRecord.created_at >= start_dt, VoiceRecord.created_at <= end_dt)

        if user_id is not None:
            voice_p_query = voice_p_query.filter(VoiceRecord.user_id == user_id)

        voice_p_res = voice_p_query.first()

        # Tính thời gian xử lý trung bình STT + NLP (ms) trong kỳ lọc
        stt_latencies_ms: List[float] = []
        nlp_latencies_ms: List[float] = []

        vr_lat_q = db.query(VoiceRecord.processing_time, VoiceRecord.llm_output, VoiceRecord.intent).filter(
            VoiceRecord.created_at >= start_dt,
            VoiceRecord.created_at <= end_dt,
        )
        if user_id is not None:
            vr_lat_q = vr_lat_q.filter(VoiceRecord.user_id == user_id)

        nlp_by_model: Dict[str, List[float]] = {}
        for p_time, llm_out, rec_intent in vr_lat_q.all():
            # Trích latency_ms từ llm_output.token_usage.calls nếu có
            llm_dict = llm_out if isinstance(llm_out, dict) else None
            if llm_dict is None and isinstance(llm_out, str):
                try:
                    import json as _json
                    parsed = _json.loads(llm_out)
                    if isinstance(parsed, dict):
                        llm_dict = parsed
                except Exception:
                    llm_dict = None

            # STT: ưu tiên số đo riêng của bước STT (_pipeline_timing). Không dùng processing_time cho phiên đã qua AI
            # vì sau khi phân tích cột này bị ghi đè thành STT + NLP → ô "STT" phình to và "Tổng" bị cộng đôi.
            timing = llm_dict.get("_pipeline_timing") if isinstance(llm_dict, dict) else None
            if isinstance(timing, dict) and timing.get("stt_ms") is not None and float(timing["stt_ms"]) > 0:
                stt_latencies_ms.append(float(timing["stt_ms"]))
            elif live_stt_ms(timing):
                stt_latencies_ms.append(live_stt_ms(timing))
            elif p_time is not None and float(p_time) > 0 and not rec_intent and not timing:
                # Phiên mới qua STT, chưa phân tích: processing_time đúng là thời gian STT (giây; > 100 thì đã là ms)
                val = float(p_time)
                stt_latencies_ms.append(val * 1000.0 if val <= 100.0 else val)

            # Model của lần phân tích cuối (để tách thời gian theo model: 4B / 9B / 27B rất khác nhau)
            rec_model = None
            if isinstance(llm_dict, dict):
                tu_m = llm_dict.get("token_usage") if isinstance(llm_dict.get("token_usage"), dict) else None
                calls_m = tu_m.get("calls") if isinstance(tu_m, dict) else None
                if isinstance(calls_m, list) and calls_m and isinstance(calls_m[-1], dict):
                    rec_model = calls_m[-1].get("model")
                rec_model = rec_model or llm_dict.get("model")

            if isinstance(timing, dict) and timing.get("nlp_ms") is not None and float(timing["nlp_ms"]) > 0:
                nlp_latencies_ms.append(float(timing["nlp_ms"]))
                nlp_by_model.setdefault(str(rec_model or "Không rõ"), []).append(float(timing["nlp_ms"]))
                continue
            if isinstance(llm_dict, dict):
                tu = llm_dict.get("token_usage")
                if not isinstance(tu, dict):
                    analysis_obj = llm_dict.get("analysis")
                    if isinstance(analysis_obj, dict):
                        tu = analysis_obj.get("token_usage")
                if isinstance(tu, dict) and isinstance(tu.get("calls"), list):
                    call_sum = sum(
                        float(c["latency_ms"])
                        for c in tu["calls"]
                        if isinstance(c, dict) and c.get("latency_ms") is not None and float(c["latency_ms"]) > 0
                    )
                    if call_sum > 0:
                        nlp_latencies_ms.append(call_sum)

        # Bổ sung từ bảng SystemLog (step=LLM / step=STT) nếu có (bao phủ cả lệnh text & voice)
        try:
            from app.models.system_log_model import SystemLog
            if not nlp_latencies_ms:
                llm_log_q = db.query(SystemLog.duration_ms).filter(
                    SystemLog.step == "LLM",
                    SystemLog.duration_ms.isnot(None),
                    SystemLog.duration_ms > 0,
                    SystemLog.created_at >= start_dt,
                    SystemLog.created_at <= end_dt,
                )
                if user_id is not None:
                    llm_log_q = llm_log_q.filter(SystemLog.user_id == user_id)
                nlp_latencies_ms = [float(r[0]) for r in llm_log_q.all() if r[0] is not None]

            if not stt_latencies_ms:
                stt_log_q = db.query(SystemLog.duration_ms).filter(
                    SystemLog.step == "STT",
                    SystemLog.duration_ms.isnot(None),
                    SystemLog.duration_ms > 0,
                    SystemLog.created_at >= start_dt,
                    SystemLog.created_at <= end_dt,
                )
                if user_id is not None:
                    stt_log_q = stt_log_q.filter(SystemLog.user_id == user_id)
                stt_latencies_ms = [float(r[0]) for r in stt_log_q.all() if r[0] is not None]
        except Exception:
            pass

        avg_stt_ms = round(sum(stt_latencies_ms) / len(stt_latencies_ms), 1) if stt_latencies_ms else None
        avg_nlp_ms = round(sum(nlp_latencies_ms) / len(nlp_latencies_ms), 1) if nlp_latencies_ms else None
        if avg_stt_ms is not None and avg_nlp_ms is not None:
            avg_total_ms = round(avg_stt_ms + avg_nlp_ms, 1)
        else:
            avg_total_ms = avg_stt_ms if avg_stt_ms is not None else avg_nlp_ms

        voice_processing_summary = {
            "total": int(voice_p_res.total or 0) if voice_p_res else 0,
            "success": int(voice_p_res.success or 0) if voice_p_res else 0,
            "failed": int(voice_p_res.failed or 0) if voice_p_res else 0,
            "pending_review": int(voice_p_res.pending_review or 0) if voice_p_res else 0,
            "avg_stt_ms": avg_stt_ms,
            "avg_nlp_ms": avg_nlp_ms,
            "avg_total_ms": avg_total_ms,
            "stt_samples": len(stt_latencies_ms),
            "nlp_samples": len(nlp_latencies_ms),
            "latency_by_model": cls._latency_by_model(nlp_by_model),
        }

        # Voice processing trend (Group by ngày)
        vr_date_col = func.date(VoiceRecord.created_at)
        vr_trend_query = db.query(
            vr_date_col.label("v_date"),
            func.count(VoiceRecord.voice_id).label("total"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "SUCCESS", 1), else_=0)), 0).label("success"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status) == "FAILED", 1), else_=0)), 0).label("failed"),
            func.coalesce(func.sum(case((func.upper(VoiceRecord.status).in_(["REVIEW", "PENDING", "PROCESSING"]), 1), else_=0)), 0).label("pending_review")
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
            for row in vr_trend_rows if row[0] is not None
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

        # Activity trend: Group by ngày cho new_users, transactions, voice
        u_date_col = func.date(User.created_at)
        u_trend_q = db.query(u_date_col, func.count(User.user_id)).filter(
            User.created_at >= start_dt, User.created_at <= end_dt
        )
        if user_id is not None:
            u_trend_q = u_trend_q.filter(User.user_id == user_id)
        u_trend_map = dict(u_trend_q.group_by(u_date_col).all())

        tx_date_col = func.date(Transaction.created_at)
        tx_trend_q = db.query(tx_date_col, func.count(Transaction.transaction_id)).filter(
            Transaction.created_at >= start_dt, Transaction.created_at <= end_dt
        )
        if user_id is not None:
            tx_trend_q = tx_trend_q.filter(Transaction.user_id == user_id)
        tx_trend_map = dict(tx_trend_q.group_by(tx_date_col).all())

        vr_daily_map = {row[0]: int(row[1] or 0) for row in vr_trend_rows if row[0] is not None}

        all_trend_dates = sorted(set(u_trend_map.keys()) | set(tx_trend_map.keys()) | set(vr_daily_map.keys()))
        activity_trend = [
            {
                "date": str(d),
                "new_users": int(u_trend_map.get(d, 0)),
                "transactions": int(tx_trend_map.get(d, 0)),
                "voice_processing": int(vr_daily_map.get(d, 0)),
            }
            for d in all_trend_dates if d is not None
        ]

        # ========================================
        # 4. DATASET / DATA LAKE SUMMARY
        # ========================================
        total_vr = db.query(func.count(VoiceRecord.voice_id)).scalar() or 0
        ds_records = 0  # tính bên dưới từ registry: chỉ mẫu Admin đã duyệt nhãn (Gold)

        # Đếm đúng các bản ghi có hiệu chỉnh từ bảng UserCorrection (không đếm nhầm mọi giao dịch)
        try:
            from app.models.user_correction_model import UserCorrection
            corrections = db.query(func.count(func.distinct(UserCorrection.voice_record_id))).scalar() or 0
        except Exception:
            corrections = 0

        # Đọc tiến độ huấn luyện thực tế từ Data Lake training_registry.json
        from app.services.data_lake_service import DataLakeService
        registry = DataLakeService.load_training_registry()
        from app.services.admin_dataset_service import AdminDatasetService
        ds_records = len(AdminDatasetService._approved_ids_with_text_and_intent(db, registry))
        trained_count = 0
        ready_count = 0
        for entry in registry.values():
            st = str((entry or {}).get("training_status") or "").upper()
            if st == "TRAINED":
                trained_count += 1
            elif st in ("READY", "EXPORTED"):
                ready_count += 1

        dataset_summary = {
            "voice_records": int(total_vr),
            "dataset_records": int(ds_records),
            "corrections": int(corrections),
            "evaluation_records": int(trained_count),
            "trained_records": int(trained_count),
            "ready_for_train_records": int(ready_count),
        }

        # ========================================
        # 5. RECENT SYSTEM ACTIVITY
        # ========================================
        recent_records = (
            db.query(VoiceRecord)
            .order_by(VoiceRecord.created_at.desc(), VoiceRecord.voice_id.desc())
            .limit(10)
            .all()
        )
        recent_activity = [
            {
                "id": r.voice_id,
                "timestamp": r.created_at.isoformat() if r.created_at else None,
                "module": "VOICE",
                "action": f"PROCESS_{r.intent.upper()}" if r.intent else "PROCESS",
                "status": r.status or "SUCCESS",
                "description": r.transcript[:100] if r.transcript else None,
            }
            for r in recent_records
        ]

        # ========================================
        # 6. SYSTEM HEALTH
        # ========================================
        db_status = "healthy"
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            db_status = "unhealthy"

        ai_status = "healthy"
        if not (
            os.getenv("GROQ_API_KEY")
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("VLLM_BASE_URL")
            or os.getenv("LOCAL_LLM_URL")
        ):
            ai_status = "degraded"

        system_health = {
            "api": "healthy",
            "database": db_status,
            "ai_service": ai_status,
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
                "user_count": int(total_users),
                "transaction_count": int(total_tx),
                "voice_processing_count": int(system_kpis["total_voice_processing"]),
            },
        }

    # ========================================
    # Backward Compatibility Methods
    # ========================================
    @staticmethod
    def _active_model_name() -> str:
        """Tên model đang chạy theo cách ghi trong token_usage (đổi alias như GroqService: "qwen" → qwen/qwen3.8-27b)."""
        import os
        try:
            from app.configs.settings import settings
            raw = (getattr(settings, "ACTIVE_AI_MODEL", None) or os.getenv("ACTIVE_AI_MODEL") or "qwen").strip()
        except Exception:
            raw = (os.getenv("ACTIVE_AI_MODEL") or "qwen").strip()
        key = raw.lower()
        try:
            from app.ai.llm.groq_service import _GROQ_ALIASES
            if key in _GROQ_ALIASES:
                return _GROQ_ALIASES[key].lower()
        except Exception:
            pass
        if key == "vllm":
            return (os.getenv("VLLM_MODEL") or "").strip().lower()
        if key.startswith(("vllm:", "local:")):
            return key.split(":", 1)[1].strip()
        return key

    @staticmethod
    def _latency_by_model(nlp_by_model: Dict[str, List[float]]) -> List[Dict[str, Any]]:
        """Thời gian NLP theo từng model (TB, trung vị, p95), model đang chạy (ACTIVE_AI_MODEL) đánh dấu is_active."""
        active_name = AdminDashboardService._active_model_name()
        out: List[Dict[str, Any]] = []
        for model, vals in nlp_by_model.items():
            vals = sorted(vals)
            n = len(vals)
            if not n:
                continue
            mid = n // 2
            median = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0
            p95 = vals[max(0, -(-95 * n // 100) - 1)]
            out.append({
                "model": model,
                "samples": n,
                "avg_nlp_ms": round(sum(vals) / n, 1),
                "p50_nlp_ms": round(median, 1),
                "p95_nlp_ms": round(p95, 1),
                "is_active": bool(active_name) and model.lower() == active_name,
            })
        out.sort(key=lambda r: (not r["is_active"], -r["samples"]))
        return out

    @classmethod
    def get_summary(cls, db: Session, period_type: Optional[str] = None, from_date: Optional[str] = None, to_date: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        return cls.get_dashboard(db=db, period_type=period_type, from_date=from_date, to_date=to_date, user_id=user_id)

    @classmethod
    def get_trends(cls, db: Session, period_type: Optional[str] = None, from_date: Optional[str] = None, to_date: Optional[str] = None, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        dash = cls.get_dashboard(db=db, period_type=period_type, from_date=from_date, to_date=to_date, user_id=user_id)
        return dash.get("activity_trend", [])

    @classmethod
    def get_top_products(cls, db: Session, **kwargs) -> List[Dict[str, Any]]:
        # Admin Dashboard không quản lý Top Products kinh doanh
        return []

    @classmethod
    def get_expense_categories(cls, db: Session, **kwargs) -> List[Dict[str, Any]]:
        # Admin Dashboard không quản lý cơ cấu chi phí kinh doanh
        return []
