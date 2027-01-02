"""
Phát tin nhắn tới các socket đang mở.

Server chạy nhiều worker, hai người trong một quán có thể nối vào hai worker khác nhau. Mỗi worker tự đọc tin mới
từ DB mỗi giây rồi phát cho socket của mình; tin gửi qua chính worker này thì phát ngay. Không ai mở màn chat thì
không đọc DB.
"""
import asyncio
import json
import logging
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from fastapi import WebSocket
from fastapi.concurrency import run_in_threadpool

from app.configs import database
from app.services.chat_service import ChatService, attachments_of, people_of, reactions_of
from app.services.websocket_manager import serialize_ws_data

logger = logging.getLogger(__name__)

POLL_SECONDS = 1.0
RETRY_SECONDS = 5.0
SEND_TIMEOUT = 3.0
# Hai worker lưu cùng lúc thì tin số nhỏ có thể hiện ra sau tin số lớn: mỗi lần đọc lùi lại một đoạn
LOOK_BACK = 50
REACTION_LOOK_BACK = timedelta(seconds=5)


def with_db(work: Callable) -> Any:
    with database.SessionLocal() as db:
        return work(db)


class Connection:
    def __init__(self, ws: WebSocket, user_id: int, owner_id: int, after_id: int):
        self.ws, self.user_id, self.owner_id = ws, user_id, owner_id
        # Tin mới nhất lúc nối: từ đó về trước app lấy bằng API lịch sử, không phát lại
        self.after_id = after_id

    async def send(self, event: str, data: Any) -> bool:
        try:
            text = json.dumps({"event": event, "data": serialize_ws_data(data)}, ensure_ascii=False)
            await asyncio.wait_for(self.ws.send_text(text), SEND_TIMEOUT)
            return True
        except Exception:  # noqa: BLE001  máy kia đã mất mạng
            return False

    async def close(self) -> None:
        try:
            await self.ws.close(code=1008)
        except Exception:  # noqa: BLE001
            pass


class ChatHub:
    def __init__(self):
        self._conns: Set[Connection] = set()
        self._task: Optional[asyncio.Task] = None
        self._wake: Optional[asyncio.Event] = None
        self._cursor = 0
        self._seen: Deque[int] = deque(maxlen=2000)
        self._reacted_at = datetime.now()
        self._seen_reactions: Deque[tuple] = deque(maxlen=2000)

    def online(self, owner_id: int) -> Set[int]:
        """Ai đang mở chat, chỉ tính trong worker này."""
        return {c.user_id for c in self._conns if c.owner_id == owner_id}

    def add(self, conn: Connection) -> None:
        if self._task is None or self._task.done():
            self._wake = asyncio.Event()
            self._task = asyncio.create_task(self._run(self._wake))
        self._conns.add(conn)

    def remove(self, conn: Connection) -> None:
        self._conns.discard(conn)
        if not self._conns and self._wake:
            self._wake.set()            # thức dậy để tự dừng

    def wake(self) -> None:
        if self._wake:
            self._wake.set()

    async def _run(self, wake: asyncio.Event) -> None:
        ready = False
        while self._conns:
            wait = POLL_SECONDS
            wake.clear()
            try:
                if not ready:
                    self._cursor, ready = await run_in_threadpool(with_db, ChatService.newest_id), True
                    self._seen.clear()
                    self._reacted_at = datetime.now()
                await self._deliver()
            except Exception as e:  # noqa: BLE001
                logger.warning("[Chat] Chưa đọc được tin mới: %s", type(e).__name__)
                wait = RETRY_SECONDS
            try:
                await asyncio.wait_for(wake.wait(), wait)
            except asyncio.TimeoutError:
                pass

    async def _deliver(self) -> None:
        owners = {c.owner_id for c in self._conns}
        if not owners:
            return
        after, started = max(self._cursor - LOOK_BACK, 0), datetime.now()
        since = self._reacted_at - REACTION_LOOK_BACK
        seen, seen_reactions = set(self._seen), set(self._seen_reactions)

        def read(db):
            rows = ChatService.since(db, after, owners)
            changes = ChatService.reactions_since(db, since, owners)
            messages = [r for r in rows if r["message_id"] not in seen]
            changed = {c["message_id"]: c for c in changes if c["key"] not in seen_reactions}
            icons = reactions_of(db, {r["message_id"] for r in messages} | set(changed))
            files = attachments_of(db, [r["message_id"] for r in messages])
            for r in messages:
                r["reactions"], r["attachment"] = icons[r["message_id"]], files.get(r["message_id"])
            shops = {r["owner_id"] for r in [*messages, *changed.values()]}
            return rows, changes, messages, changed, icons, {o: set(people_of(db, o)) for o in shops}

        rows, changes, messages, changed, icons, people = await run_in_threadpool(with_db, read)
        self._reacted_at = started
        if rows:
            self._cursor = max(self._cursor, rows[-1]["message_id"])
        self._seen.extend(r["message_id"] for r in messages)
        self._seen_reactions.extend(c["key"] for c in changes if c["key"] not in seen_reactions)
        events = [("MESSAGE", r, {k: v for k, v in r.items() if k != "owner_id"}) for r in messages]
        events += [
            ("RECALLED", c, {"message_id": mid}) if c.get("recalled")
            else ("REACTION", c, {"message_id": mid, "reactions": icons[mid]})
            for mid, c in changed.items()
        ]
        if events:
            await asyncio.gather(*(self._push(c, events, people[c.owner_id]) for c in list(self._conns) if c.owner_id in people))

    async def _push(self, conn: Connection, events: List[Tuple[str, Dict[str, Any], Any]], people: Set[int]) -> None:
        if conn.user_id not in people:      # đã bị cho nghỉ hoặc tự rời
            self.remove(conn)
            await conn.close()
            return
        for name, about, data in events:
            if about["owner_id"] != conn.owner_id or (name == "MESSAGE" and about["message_id"] <= conn.after_id):
                continue
            if about["recipient_id"] is None or conn.user_id in (about["recipient_id"], about["sender_id"]):
                if not await conn.send(name, data):
                    self.remove(conn)
                    await conn.close()
                    return


chat_hub = ChatHub()
