"""
Nhắc công nợ (notificationType = DEBT_REMINDER).

Mỗi ngày quét các khoản nợ chưa thanh toán xong (UNPAID / PARTIAL, còn dư nợ) đã quá
DEBT_REMINDER_AFTER_DAYS ngày (mặc định 7) và gửi MỘT thông báo tổng hợp cho mỗi chủ sổ:
số khoản cần thu từ khách, số khoản cần trả nhà cung cấp và tổng tiền.
Mỗi người nhận tối đa 1 lần trong DEBT_REMINDER_COOLDOWN_DAYS ngày (mặc định 3).
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.debt_model import Debt
from app.utils.reminder_window import CHECK_EVERY_SECONDS, START_HOUR, should_run, vn_now

logger = logging.getLogger(__name__)

AFTER_DAYS = int(os.getenv("DEBT_REMINDER_AFTER_DAYS", "7"))
COOLDOWN_DAYS = int(os.getenv("DEBT_REMINDER_COOLDOWN_DAYS", "3"))


def _vnd(value) -> str:
    return f"{int(Decimal(value or 0)):,}".replace(",", ".")


def build_message(summary: Dict[str, Dict[str, Any]], after_days: int) -> Optional[Dict[str, str]]:
    rec = summary.get("RECEIVABLE") or {"count": 0, "total": 0}
    pay = summary.get("PAYABLE") or {"count": 0, "total": 0}
    parts = []
    if rec["count"]:
        parts.append(f"{rec['count']} khoản cần thu từ khách (tổng {_vnd(rec['total'])} đ)")
    if pay["count"]:
        parts.append(f"{pay['count']} khoản cần trả nhà cung cấp (tổng {_vnd(pay['total'])} đ)")
    if not parts:
        return None
    return {
        "title": "Nhắc công nợ 💰",
        "description": f"Bạn có {' và '.join(parts)} đã quá {after_days} ngày. Mở Sổ nợ để theo dõi và thu/trả nợ.",
    }


class FirestoreCooldown:
    def last_sent(self, user_id: str) -> Optional[datetime]:
        from app.configs.firebase import db
        doc = db.collection("user_activity").document(user_id).get()
        if not doc.exists:
            return None
        value = (doc.to_dict() or {}).get("lastDebtReminderAt")
        if not value:
            return None
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return value.replace(tzinfo=None) if isinstance(value, datetime) else None

    def mark_sent(self, user_id: str, at: datetime) -> None:
        from app.configs.firebase import db
        db.collection("user_activity").document(user_id).set(
            {"userId": user_id, "lastDebtReminderAt": at.isoformat()}, merge=True
        )


class DebtReminderService:

    @staticmethod
    def overdue_summary(db: Session, after_days: int = AFTER_DAYS, now: Optional[datetime] = None) -> Dict[str, Dict]:
        """{user_id: {"RECEIVABLE": {"count", "total"}, "PAYABLE": {...}}} của các khoản nợ quá hạn."""
        now = now or datetime.now()
        cutoff = now - timedelta(days=after_days)
        rows = (
            db.query(Debt.user_id, Debt.direction, func.count(Debt.debt_id), func.sum(Debt.remaining_debt))
            .filter(Debt.status.in_(("UNPAID", "PARTIAL")), Debt.remaining_debt > 0, Debt.created_at <= cutoff)
            .group_by(Debt.user_id, Debt.direction)
            .all()
        )
        result: Dict[str, Dict] = {}
        for user_id, direction, count, total in rows:
            result.setdefault(str(user_id), {})[direction] = {"count": int(count), "total": total or 0}
        return result

    @staticmethod
    def check_and_notify(db: Session, after_days: int = AFTER_DAYS, cooldown_days: int = COOLDOWN_DAYS,
                         now: Optional[datetime] = None, cooldown=None,
                         notify: Optional[Callable[[dict], Any]] = None) -> Dict[str, int]:
        now = now or datetime.now()
        cooldown = cooldown or FirestoreCooldown()
        if notify is None:
            from app.services.notification_service import NotificationService
            notify = NotificationService.create_notification

        summary = DebtReminderService.overdue_summary(db, after_days, now)
        notified = 0
        for user_id, per_dir in summary.items():
            try:
                last = cooldown.last_sent(user_id)
                if last and now - last < timedelta(days=cooldown_days):
                    continue
                content = build_message(per_dir, after_days)
                if not content:
                    continue
                notify({
                    "userId": user_id,
                    **content,
                    "icon": "wallet",
                    "iconColor": "#FFFFFF",
                    "borderColor": "#F59E0B",
                    "notificationType": "DEBT_REMINDER",
                    "isRead": False,
                })
                cooldown.mark_sent(user_id, now)
                notified += 1
            except Exception as e:
                logger.warning(f"[DebtReminder] Lỗi gửi nhắc nợ cho user {user_id}: {e}")
        logger.info(f"[DebtReminder] Đã nhắc nợ {notified}/{len(summary)} người dùng")
        return {"users_with_overdue": len(summary), "notified": notified}


class DebtReminderScheduler:
    """Chạy nền 1 lần/ngày, trong giờ cho phép (utils/reminder_window). Tắt bằng DEBT_REMINDER_ENABLED=false."""

    _is_running = False
    _task = None

    @classmethod
    def start(cls):
        if cls._is_running or os.getenv("DEBT_REMINDER_ENABLED", "true").strip().lower() in ("0", "false", "no", "off"):
            return
        cls._is_running = True
        cls._task = asyncio.create_task(cls._loop())
        logger.info(f"[DebtReminderScheduler] Started (từ {START_HOUR}h mỗi ngày, nợ quá {AFTER_DAYS} ngày)")

    @classmethod
    def stop(cls):
        cls._is_running = False
        if cls._task:
            cls._task.cancel()

    @classmethod
    async def _loop(cls):
        await asyncio.sleep(90)
        last_run = None
        while cls._is_running:
            try:
                now = vn_now()
                if should_run(now, last_run):
                    await asyncio.to_thread(cls._job)
                    last_run = now.date()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[DebtReminderScheduler] Loop error: {e}", exc_info=True)
            try:
                await asyncio.sleep(CHECK_EVERY_SECONDS)
            except asyncio.CancelledError:
                break

    @staticmethod
    def _job():
        from app.configs.database import get_db_session
        with get_db_session() as db:
            return DebtReminderService.check_and_notify(db)
