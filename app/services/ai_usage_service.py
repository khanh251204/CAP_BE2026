"""
Đếm số câu AI theo quán mỗi ngày (giờ Việt Nam) và chặn khi vượt mức của gói.

- Chỉ tính câu AI hiểu và trả được kết quả; Chọn nhanh, câu lỗi / thiếu thông tin không tính.
- Mức gói (`daily_limit`) là mức mời nâng gói; được dùng lố thêm 25% rồi mới chặn, để không ngắt giữa buổi bán.
- Lỗi DB (kể cả chưa tạo bảng) → coi như chưa dùng câu nào, không làm gãy luồng ghi sổ.
"""
import logging
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ai_usage_daily_model import AIUsageDaily
from app.services import ai_feature_service as ai

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))
WARN_RATIO = 0.8
OVER_RATIO = 1.25
CACHE_TTL_SECONDS = 30.0

_lock = threading.Lock()
# payer_id -> (hết hạn cache, ngày, số câu)
_cache: Dict[int, Tuple[float, date, int]] = {}


def today() -> date:
    return datetime.now(VN_TZ).date()


@dataclass(frozen=True)
class DailyUsage:
    used: int
    limit: Optional[int]  # None = không giới hạn

    @property
    def hard_limit(self) -> Optional[int]:
        return None if self.limit is None else int(self.limit * OVER_RATIO)

    @property
    def is_blocked(self) -> bool:
        return self.hard_limit is not None and self.used >= self.hard_limit

    def to_dict(self) -> dict:
        return {
            "used": self.used,
            "limit": self.limit,
            "remaining": None if self.limit is None else max(0, self.limit - self.used),
            "is_blocked": self.is_blocked,
        }


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def counts_today(db: Session, payer_ids: Iterable[int]) -> Dict[int, int]:
    ids = set(payer_ids)
    if not ids:
        return {}
    try:
        rows = db.query(AIUsageDaily.user_id, AIUsageDaily.used_count).filter(
            AIUsageDaily.usage_date == today(), AIUsageDaily.user_id.in_(ids)
        ).all()
        return {uid: int(n) for uid, n in rows}
    except Exception as exc:
        db.rollback()
        logger.warning("Không đọc được AI_Usage_Daily: %s", exc)
        return {}


def _used_today(payer_id: int, db: Optional[Session]) -> int:
    day, now = today(), time.monotonic()
    if db is None:
        with _lock:
            hit = _cache.get(payer_id)
        if hit and now < hit[0] and hit[1] == day:
            return hit[2]
    own = None
    try:
        if db is None:
            from app.configs.database import get_db_session
            own = get_db_session()
        used = counts_today(db or own, [payer_id]).get(payer_id, 0)
    except Exception as exc:
        logger.warning("Không đọc được số câu AI hôm nay: %s", exc)
        used = 0
    finally:
        if own is not None:
            own.close()
    with _lock:
        _cache[payer_id] = (now + CACHE_TTL_SECONDS, day, used)
    return used


def get_usage(cfg: ai.UserAIConfig, db: Optional[Session] = None) -> DailyUsage:
    limit = ai.plan_daily_limit(cfg, ai.get_plans(db))
    return DailyUsage(used=_used_today(cfg.payer_id, db), limit=limit)


def _bigger_plan_name(limit: int) -> Optional[str]:
    """Gói trả phí gần nhất có nhiều câu hơn mức đang dùng."""
    options = [
        p for p in ai.get_plans().values()
        if p.get("price_vnd") and (p.get("daily_limit") is None or p["daily_limit"] > limit)
    ]
    return min(options, key=lambda p: p["price_vnd"])["name"] if options else None


def limit_message(usage: DailyUsage) -> str:
    bigger = _bigger_plan_name(usage.limit)
    upgrade = f"Nâng lên {bigger} để dùng tiếp ngay, hoặc chờ" if bigger else "Chờ"
    return f"Hôm nay quán đã dùng {usage.used} câu AI, hết lượt trong ngày. {upgrade} sang ngày mai. Chọn nhanh vẫn dùng bình thường."


def check_blocked(cfg: ai.UserAIConfig) -> Optional[Tuple[str, str]]:
    """(mã lỗi, câu báo) nếu gói hết hạn hoặc hết lượt hôm nay; None = được dùng AI."""
    if cfg.is_expired:
        return "AI_PLAN_EXPIRED", ai.plan_expired_message(cfg)
    usage = get_usage(cfg)
    if usage.is_blocked:
        return "AI_DAILY_LIMIT", limit_message(usage)
    return None


def _notice(usage: DailyUsage) -> Optional[str]:
    """Chỉ nhắc ở mốc 80%, lúc chạm mức gói, rồi mỗi 10 câu dùng lố."""
    if usage.limit is None:
        return None
    if usage.used == int(usage.limit * WARN_RATIO) and usage.used < usage.limit:
        return f"Còn {usage.limit - usage.used} câu AI trong hôm nay."
    over = usage.used - usage.limit
    left = usage.hard_limit - usage.used
    if over >= 0 and over % 10 == 0 and left > 0:
        bigger = _bigger_plan_name(usage.limit)
        tail = f" Quán bán nhiều nên chuyển sang {bigger}." if bigger else ""
        return f"Đã dùng {usage.used} câu AI hôm nay, còn dùng thêm được {left} câu.{tail}"
    return None


def count_one(user_id: int) -> Tuple[int, Optional[str]]:
    """Tính thêm một câu vào cache, trả (chủ quán để ghi DB, câu nhắc nếu có)."""
    cfg = ai.get_user_ai_config(user_id)
    usage = get_usage(cfg)
    usage = DailyUsage(used=usage.used + 1, limit=usage.limit)
    with _lock:
        hit = _cache.get(cfg.payer_id)
        if hit:
            _cache[cfg.payer_id] = (hit[0], hit[1], usage.used)
    return cfg.payer_id, _notice(usage)


def save_one(payer_id: int, day: Optional[date] = None) -> None:
    """Cộng 1 câu vào DB (cộng ngay trong câu UPDATE nên nhiều máy cùng ghi không mất lượt)."""
    from app.configs.database import get_db_session

    day = day or today()
    db = get_db_session()

    def bump() -> int:
        n = db.query(AIUsageDaily).filter(
            AIUsageDaily.user_id == payer_id, AIUsageDaily.usage_date == day
        ).update(
            {AIUsageDaily.used_count: AIUsageDaily.used_count + 1, AIUsageDaily.updated_at: datetime.now()},
            synchronize_session=False,
        )
        db.commit()
        return n

    try:
        if not bump():
            try:
                db.add(AIUsageDaily(user_id=payer_id, usage_date=day, used_count=1))
                db.commit()
            except IntegrityError:  # máy khác vừa tạo dòng của hôm nay
                db.rollback()
                bump()
    except Exception as exc:
        db.rollback()
        logger.warning("Không ghi được AI_Usage_Daily: %s", exc)
    finally:
        db.close()
