"""
Giờ được phép gửi thông báo nhắc nhở (giờ Việt Nam), để push không đến lúc nửa đêm
chỉ vì server vừa khởi động lại. Các job nhắc kiểm tra mỗi CHECK_EVERY_SECONDS và
chạy tối đa 1 lần/ngày; sau khi restart, cooldown của từng job chống gửi lặp.
"""
import os
from datetime import date, datetime, timedelta, timezone
from typing import Optional

VN_TZ = timezone(timedelta(hours=7))
START_HOUR = int(os.getenv("REMINDER_START_HOUR", "9"))
END_HOUR = int(os.getenv("REMINDER_END_HOUR", "20"))
CHECK_EVERY_SECONDS = 900


def vn_now() -> datetime:
    return datetime.now(VN_TZ)


def should_run(now: datetime, last_run: Optional[date]) -> bool:
    return START_HOUR <= now.hour < END_HOUR and now.date() != last_run
