"""Nhắn tin giữa chủ và nhân viên: danh sách và lịch sử qua API, gửi nhận trực tiếp qua WebSocket."""
import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path as PathParam, Query, UploadFile, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id
from app.services import chat_media
from app.services.chat_hub import Connection, chat_hub, with_db
from app.services.chat_service import GROUP_TITLE, MAX_LENGTH, ChatService, Shop, shop_of
from app.services.websocket_manager import authenticate_websocket_user

logger = logging.getLogger(__name__)

NOT_READY = "Tin nhắn đang tạm nghỉ. Bạn thử lại sau nhé."
# Tối đa số tin mỗi người gửi trong một khoảng thời gian (giây), tính theo từng kết nối
BURST, BURST_SECONDS = 20, 10
MAX_ID = 2_147_483_647
# Tổng ảnh, video một cửa hàng được để trên máy chủ cùng lúc
MAX_STORE_BYTES = 1024 * chat_media.MB
MEDIA_TEXT = {"image": "Đã gửi một ảnh", "video": "Đã gửi một video"}


Reaction = Literal["like", "love", "haha", "wow", "sad", "angry"]


class ReactionOut(BaseModel):
    user_id: int
    name: str
    reaction: Reaction
    count: int = 1


class AttachmentOut(BaseModel):
    kind: Literal["image", "video"]
    mime: str
    size: int
    width: Optional[int] = None
    height: Optional[int] = None
    duration_ms: Optional[int] = None
    expired: bool = Field(..., description="true: máy chủ đã xóa tệp, chỉ còn trên điện thoại đã tải")


class MessageOut(BaseModel):
    message_id: int
    sender_id: int
    sender_name: str
    recipient_id: Optional[int] = None
    client_id: str
    content: str
    created_at: datetime
    reactions: List[ReactionOut] = []
    attachment: Optional[AttachmentOut] = None
    recalled: bool = False


class ConversationOut(BaseModel):
    peer_id: Optional[int] = Field(None, description="null = nhóm chung")
    title: str
    is_owner: bool
    member_count: int
    last_message: Optional[MessageOut] = None
    unread: int


class ChatOverview(BaseModel):
    me: int
    is_owner: bool
    conversations: List[ConversationOut]


class HistoryOut(BaseModel):
    messages: List[MessageOut]
    has_more: bool


class PresencePerson(BaseModel):
    user_id: int
    seconds_ago: int


class PresenceOut(BaseModel):
    tracked: bool = Field(..., description="false: cửa hàng chưa có người khác, không ghi gì")
    people: List[PresencePerson]


class SendCommand(BaseModel):
    action: Literal["send"]
    peer_id: Optional[int] = Field(None, ge=1, le=MAX_ID)
    client_id: str = Field(..., min_length=8, max_length=40)
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LENGTH)]


class ReadCommand(BaseModel):
    action: Literal["read"]
    peer_id: Optional[int] = Field(None, ge=1, le=MAX_ID)
    message_id: int = Field(..., ge=1, le=MAX_ID)


class ReactCommand(BaseModel):
    action: Literal["react"]
    message_id: int = Field(..., ge=1, le=MAX_ID)
    reaction: Optional[Reaction] = Field(None, description="null = bỏ icon")
    increment: bool = False


class RecallCommand(BaseModel):
    action: Literal["recall"]
    message_id: int = Field(..., ge=1, le=MAX_ID)


class PingCommand(BaseModel):
    action: Literal["ping"]


_command = TypeAdapter(Annotated[Union[SendCommand, ReadCommand, ReactCommand, RecallCommand, PingCommand], Field(discriminator="action")])

chat_router = APIRouter(prefix="/store/chat", tags=["Store Chat"])


@chat_router.get("", response_model=ChatOverview, summary="Các cuộc chat: nhóm chung (từ 2 nhân viên) và chat riêng")
def chat_overview(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    try:
        return ChatService.overview(db, user_id)
    except (OperationalError, ProgrammingError) as e:       # DB chưa tạo bảng chat
        logger.warning("[Chat] Chưa đọc được bảng chat: %s", type(e).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_READY)


@chat_router.get("/messages", response_model=HistoryOut, summary="Lịch sử một cuộc chat, tin cũ trước")
def chat_history(
    peer_id: Optional[int] = Query(None, ge=1, le=MAX_ID, description="Bỏ trống = nhóm chung"),
    before_id: Optional[int] = Query(None, ge=1, le=MAX_ID),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_actor_user_id),
):
    try:
        return ChatService.history(db, user_id, peer_id, before_id, limit)
    except (OperationalError, ProgrammingError) as e:
        logger.warning("[Chat] Chưa đọc được bảng chat: %s", type(e).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_READY)


@chat_router.post("/presence", response_model=PresenceOut, summary="Báo mình đang mở app, xem ai đang hoạt động")
def chat_presence(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    try:
        return ChatService.presence(db, user_id)
    except (OperationalError, ProgrammingError) as e:
        logger.warning("[Chat] Chưa đọc được bảng chat: %s", type(e).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_READY)


def _push_offline(recipients: List[int], title: str, body: str, peer_id: Optional[int]) -> None:
    """Báo trên điện thoại cho người không mở chat. Không ghi vào mục Thông báo, tin đã có chỗ riêng."""
    from app.services.fcm_service import FCMService
    for uid in recipients:
        try:
            FCMService.send_push_to_user(uid, title, body, {"notificationType": "CHAT", "peerId": str(peer_id or "")})
        except Exception as e:  # noqa: BLE001
            logger.warning("[Chat] Không gửi được thông báo đẩy: %s", type(e).__name__)


def _announce(shop: Shop, peer_id: Optional[int], message: Dict[str, Any]) -> None:
    """Phát ngay cho người đang mở chat, báo đẩy cho người không mở."""
    chat_hub.wake()
    targets = [uid for uid in shop.people if uid != shop.me] if peer_id is None else [peer_id]
    online = chat_hub.online(shop.owner_id)
    offline = [uid for uid in targets if uid not in online]
    if offline:
        name, content = message["sender_name"], message["content"]
        title = f"{name} · {GROUP_TITLE}" if peer_id is None else name
        body = content if len(content) <= 120 else content[:119] + "…"
        # Với người nhận chat riêng, cuộc chat cần mở là cuộc với người gửi
        peer = None if peer_id is None else shop.me
        asyncio.get_running_loop().run_in_executor(None, _push_offline, offline, title, body, peer)


async def _send(conn: Connection, cmd: SendCommand) -> None:
    def work(db: Session):
        shop = shop_of(db, conn.user_id)
        if shop.owner_id != conn.owner_id:      # đã đổi cửa hàng từ lúc nối
            return shop, None
        return shop, ChatService.send(db, shop, cmd.peer_id, cmd.content, cmd.client_id)

    shop, message = await run_in_threadpool(with_db, work)
    if message is None:
        chat_hub.remove(conn)
        await conn.close()
        return
    if message.pop("duplicate"):
        await conn.send("MESSAGE", message)
        return
    _announce(shop, cmd.peer_id, message)


@chat_router.post("/media", response_model=MessageOut, summary="Gửi ảnh hoặc video ngắn (tối đa 30 giây, 30 MB)")
async def chat_send_media(
    file: UploadFile = File(...),
    client_id: str = Form(..., min_length=8, max_length=40),
    peer_id: Optional[int] = Form(None, ge=1, le=MAX_ID, description="Bỏ trống = nhóm chung"),
    user_id: int = Depends(get_actor_user_id),
):
    def work(db: Session):
        shop = shop_of(db, user_id)
        used = ChatService.check_upload(db, shop, peer_id)
        db.rollback()       # không giữ kết nối DB trong lúc ghi và kiểm tệp
        media = chat_media.store(file.file)
        kept = False
        try:
            if used + media.size > MAX_STORE_BYTES:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                    "Quán đã gửi nhiều ảnh, video trong tuần này. Bạn thử lại sau vài ngày nhé.")
            message = ChatService.send(db, shop, peer_id, MEDIA_TEXT[media.kind], client_id, media)
            kept = not message["duplicate"]
            return shop, message
        finally:
            if not kept:
                chat_media.discard(media.file_name)

    try:
        shop, message = await run_in_threadpool(with_db, work)
    except (OperationalError, ProgrammingError) as e:
        logger.warning("[Chat] Chưa lưu được tệp: %s", type(e).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_READY)
    if not message.pop("duplicate"):
        _announce(shop, peer_id, message)
    return message


@chat_router.get("/media/{message_id}", response_class=FileResponse, summary="Tải ảnh, video của một tin về máy")
async def chat_media_file(message_id: int = PathParam(..., ge=1, le=MAX_ID), user_id: int = Depends(get_actor_user_id)):
    def work(db: Session):
        file = ChatService.attachment(db, shop_of(db, user_id), message_id)
        path = chat_media.path_of(file.file_name)
        return (path if file.expires_at > datetime.now() and path.is_file() else None), file.mime

    try:
        path, mime = await run_in_threadpool(with_db, work)
    except (OperationalError, ProgrammingError) as e:
        logger.warning("[Chat] Chưa đọc được tệp: %s", type(e).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_READY)
    if path is None:
        raise HTTPException(status.HTTP_410_GONE, "Tệp đã hết hạn trên máy chủ.")
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


async def _react(conn: Connection, cmd: ReactCommand) -> None:
    def work(db: Session):
        shop = shop_of(db, conn.user_id)
        if shop.owner_id == conn.owner_id:
            ChatService.react(db, shop, cmd.message_id, cmd.reaction, increment=cmd.increment)

    await run_in_threadpool(with_db, work)
    chat_hub.wake()


async def _recall(conn: Connection, cmd: RecallCommand) -> None:
    def work(db: Session):
        shop = shop_of(db, conn.user_id)
        if shop.owner_id == conn.owner_id:
            ChatService.recall(db, shop, cmd.message_id)

    await run_in_threadpool(with_db, work)
    chat_hub.wake()


async def _read(conn: Connection, cmd: ReadCommand) -> None:
    def work(db: Session):
        shop = shop_of(db, conn.user_id)
        if shop.owner_id == conn.owner_id:
            ChatService.mark_read(db, shop, cmd.peer_id, cmd.message_id)

    await run_in_threadpool(with_db, work)


@chat_router.websocket("/ws")
async def chat_ws(websocket: WebSocket, token: Optional[str] = Query(None)):
    """
    App gửi: {"action": "send", "peer_id": null | số, "client_id": "...", "content": "..."}
             {"action": "read", "peer_id": null | số, "message_id": số}
             {"action": "react", "message_id": số, "reaction": "like" | ... | null}
             {"action": "ping"}
    Server gửi: READY, MESSAGE (cả cho người gửi, kèm client_id để biết đã lưu),
                REACTION (toàn bộ icon hiện có của một tin), ERROR, PONG
    """
    try:
        # Đăng nhập chỉ trả cookie nên app thường không có mã để gửi qua ?token=
        user_id = authenticate_websocket_user(websocket, token)
        shop, newest = await run_in_threadpool(with_db, lambda db: (shop_of(db, user_id), ChatService.newest_id(db)))
    except Exception:  # noqa: BLE001
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    await websocket.accept()
    conn = Connection(websocket, shop.me, shop.owner_id, newest)
    chat_hub.add(conn)
    sent = deque(maxlen=BURST)
    try:
        await conn.send("READY", {})
        while True:
            text = await websocket.receive_text()
            try:
                cmd = _command.validate_json(text)
            except ValidationError:
                await conn.send("ERROR", {"client_id": _client_id(text), "message": "Tin này không gửi được."})
                continue
            if isinstance(cmd, PingCommand):
                await conn.send("PONG", {})
                continue
            client_id = getattr(cmd, "client_id", None)
            try:
                if isinstance(cmd, ReadCommand):
                    await _read(conn, cmd)
                    continue
                now = time.monotonic()
                if len(sent) == BURST and now - sent[0] < BURST_SECONDS:
                    await conn.send("ERROR", {"client_id": client_id, "message": "Bạn nhắn nhanh quá. Chờ vài giây rồi gửi lại nhé."})
                    continue
                sent.append(now)
                if isinstance(cmd, ReactCommand):
                    await _react(conn, cmd)
                elif isinstance(cmd, RecallCommand):
                    await _recall(conn, cmd)
                else:
                    await _send(conn, cmd)
            except HTTPException as e:
                await conn.send("ERROR", {"client_id": client_id, "message": e.detail})
            except Exception as e:  # noqa: BLE001
                logger.warning("[Chat] Lỗi xử lý tin: %s", type(e).__name__)
                await conn.send("ERROR", {"client_id": client_id, "message": NOT_READY})
    except (WebSocketDisconnect, RuntimeError):     # RuntimeError: socket đã bị phía server đóng
        pass
    finally:
        chat_hub.remove(conn)


def _client_id(text: str) -> Optional[str]:
    """Báo lỗi kèm đúng tin nào để app đánh dấu tin đó."""
    try:
        value = json.loads(text).get("client_id")
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None
