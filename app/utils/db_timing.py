"""
Đếm số truy vấn DB và tổng thời gian chờ DB trong một đoạn xử lý (vd một lần Agent.run).

Dùng ContextVar giữ một dict đếm: asyncio.to_thread chép context sang thread nên truy vấn chạy trong
thread con vẫn cộng vào đúng dict của request đó. Ngoài đoạn đo (chưa gọi start) thì không đếm gì.
"""
import time
from contextvars import ContextVar
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import event

_db_stats: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_db_stats", default=None)
_installed_engines: set = set()


def start() -> Tuple[Dict[str, Any], Any]:
    """Bắt đầu đếm. Trả về (dict số đo, token để stop)."""
    stats: Dict[str, Any] = {"db_queries": 0, "db_ms": 0.0}
    return stats, _db_stats.set(stats)


def stop(token: Any) -> None:
    try:
        _db_stats.reset(token)
    except (ValueError, LookupError):
        _db_stats.set(None)


def install(engine) -> None:
    """Gắn bộ đếm vào engine (gọi một lần lúc tạo engine)."""
    if id(engine) in _installed_engines:
        return
    _installed_engines.add(id(engine))

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        if _db_stats.get() is not None:
            conn.info.setdefault("_q_start", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):
        stats = _db_stats.get()
        starts = conn.info.get("_q_start")
        if stats is None or not starts:
            return
        stats["db_queries"] += 1
        stats["db_ms"] += (time.perf_counter() - starts.pop()) * 1000.0
