"""
Nhắn tin trong cửa hàng: chủ và các nhân viên đã được duyệt.

Số cuộc chat theo số nhân viên: 1 người thì chỉ có chat riêng, từ 2 người có thêm nhóm chung.
Luôn đọc thẳng Store_Member chứ không qua cache quyền: cho nghỉ là hết nhắn được ngay.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query, Session

from app.models.chat_model import ChatAttachment, ChatMessage, ChatPresence, ChatReaction, ChatRead
from app.models.store_member_model import StoreMember
from app.models.user_model import User
from app.services.chat_media import KEEP_DAYS, Media

GROUP_MIN_STAFF = 2
MAX_LENGTH = 1000
GROUP = 0       # peer_user_id của nhóm chung trong Chat_Read
GROUP_TITLE = "Nhóm chung"
RECALLED_CONTENT = "__VOICECASH_RECALLED__"
RECALLED_LABEL = "Tin nhắn đã được thu hồi"
# App báo mỗi phút; ghi DB thưa hơn số lần app hỏi
PRESENCE_WRITE_SECONDS = 30


@dataclass(frozen=True)
class Shop:
    me: int
    owner_id: int
    people: Dict[int, str]              # chủ và nhân viên đang làm, gồm cả mình
    joined_at: Optional[datetime]       # chủ thì không có

    @property
    def has_group(self) -> bool:
        return len(self.people) - 1 >= GROUP_MIN_STAFF


def people_of(db: Session, owner_id: int) -> Dict[int, str]:
    rows = (
        db.query(User.user_id, User.full_name).join(StoreMember, StoreMember.user_id == User.user_id)
        .filter(StoreMember.owner_user_id == owner_id, StoreMember.status == "ACTIVE")
        .order_by(StoreMember.member_id).all()
    )
    owner = db.query(User.user_id, User.full_name).filter(User.user_id == owner_id).all()
    return {uid: name for uid, name in owner + rows}


def shop_of(db: Session, user_id: int) -> Shop:
    user = db.query(User.user_id, User.lock_until).filter(User.user_id == user_id).first()
    if not user or (user.lock_until and user.lock_until > datetime.utcnow()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Tài khoản không dùng được.")
    member = db.query(StoreMember).filter_by(user_id=user_id, status="ACTIVE").first()
    owner_id = member.owner_user_id if member else user_id
    return Shop(user_id, owner_id, people_of(db, owner_id), member.created_at if member else None)


def _check_peer(shop: Shop, peer_id: Optional[int]) -> None:
    if peer_id is None:
        if not shop.has_group:
            raise HTTPException(status.HTTP_409_CONFLICT, "Nhóm chung chỉ có khi cửa hàng từ 2 nhân viên trở lên.")
    elif peer_id == shop.me or peer_id not in shop.people:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Người này không còn trong cửa hàng.")


def _in_group(shop: Shop):
    rule = ChatMessage.recipient_user_id.is_(None)
    # Nhân viên mới không xem được chuyện trong nhóm trước lúc mình vào
    return and_(rule, ChatMessage.created_at >= shop.joined_at) if shop.joined_at else rule


def _in_conversation(shop: Shop, peer_id: Optional[int]):
    if peer_id is None:
        return _in_group(shop)
    return or_(
        and_(ChatMessage.sender_user_id == shop.me, ChatMessage.recipient_user_id == peer_id),
        and_(ChatMessage.sender_user_id == peer_id, ChatMessage.recipient_user_id == shop.me),
    )


def _visible(db: Session, shop: Shop, message_id: int) -> None:
    """Báo lỗi nếu tin này không nằm trong cuộc chat nào của mình."""
    m = db.query(ChatMessage).filter_by(message_id=message_id, owner_user_id=shop.owner_id).first()
    missing = HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy tin nhắn này.")
    if not m:
        raise missing
    if m.recipient_user_id is None:
        if shop.joined_at and m.created_at < shop.joined_at:
            raise missing
        _check_peer(shop, None)
    elif shop.me not in (m.sender_user_id, m.recipient_user_id):
        raise missing
    else:
        _check_peer(shop, m.recipient_user_id if m.sender_user_id == shop.me else m.sender_user_id)


def _rows(db: Session) -> Query:
    return db.query(ChatMessage, User.full_name).join(User, User.user_id == ChatMessage.sender_user_id)


def _parse_reaction(raw: Optional[str]) -> tuple[Optional[str], int]:
    if not raw:
        return None, 0
    if ":" in raw:
        kind, _, num = raw.partition(":")
        try:
            return kind, max(1, min(int(num), 99))
        except ValueError:
            return kind, 1
    return raw, 1


def _encode_reaction(kind: Optional[str], count: int) -> Optional[str]:
    if not kind or count <= 0:
        return None
    capped = min(count, 99)
    return kind if capped == 1 else f"{kind}:{capped}"


def reactions_of(db: Session, message_ids: Iterable[int]) -> Dict[int, List[Dict[str, Any]]]:
    ids = list(message_ids)
    out: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
    if ids:
        rows = (
            db.query(ChatReaction, User.full_name).join(User, User.user_id == ChatReaction.user_id)
            .filter(ChatReaction.message_id.in_(ids), ChatReaction.reaction.isnot(None))
            .order_by(ChatReaction.updated_at).all()
        )
        for r, name in rows:
            kind, count = _parse_reaction(r.reaction)
            if kind:
                out[r.message_id].append({"user_id": r.user_id, "name": name, "reaction": kind, "count": count})
    return out


def attachments_of(db: Session, message_ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
    ids, now = list(message_ids), datetime.now()
    if not ids:
        return {}
    return {a.message_id: {
        "kind": a.kind, "mime": a.mime, "size": a.size, "width": a.width, "height": a.height,
        "duration_ms": a.duration_ms, "expired": a.expires_at <= now,
    } for a in db.query(ChatAttachment).filter(ChatAttachment.message_id.in_(ids))}


def to_dict(m: ChatMessage, sender_name: str, reactions: Iterable[Dict[str, Any]] = (),
            attachment: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    recalled = m.content == RECALLED_CONTENT
    return {
        "message_id": m.message_id, "sender_id": m.sender_user_id, "sender_name": sender_name,
        "recipient_id": m.recipient_user_id, "client_id": m.client_id,
        "content": RECALLED_LABEL if recalled else m.content,
        "created_at": m.created_at,
        "reactions": [] if recalled else list(reactions),
        "attachment": None if recalled else attachment,
        "recalled": recalled,
    }


class ChatService:

    @staticmethod
    def overview(db: Session, user_id: int) -> Dict[str, Any]:
        shop = shop_of(db, user_id)
        me = shop.me
        peers: List[Optional[int]] = [uid for uid in shop.people if uid != me]
        if shop.has_group:
            peers.insert(0, None)
        last, unread = ChatService._summary(db, shop) if peers else ({}, {})
        items = [{
            "peer_id": p,
            "title": GROUP_TITLE if p is None else shop.people[p],
            "is_owner": p == shop.owner_id,
            "member_count": len(shop.people) if p is None else 2,
            "last_message": last.get(p or GROUP),
            "unread": unread.get(p or GROUP, 0),
        } for p in peers]
        # Nhóm chung luôn đứng đầu, còn lại ai mới nhắn thì lên trên
        items.sort(key=lambda i: (i["peer_id"] is not None, -(i["last_message"] or {"message_id": 0})["message_id"]))
        return {"me": me, "is_owner": me == shop.owner_id, "conversations": items}

    @staticmethod
    def _summary(db: Session, shop: Shop):
        """Tin cuối và số tin chưa đọc của mọi cuộc chat, gom trong ba truy vấn dù có bao nhiêu nhân viên."""
        me, m = shop.me, ChatMessage
        peer = case((m.recipient_user_id.is_(None), GROUP), (m.sender_user_id == me, m.recipient_user_id),
                    else_=m.sender_user_id)
        mine = db.query(m.message_id.label("id"), m.sender_user_id.label("sender"), peer.label("peer")).filter(
            m.owner_user_id == shop.owner_id,
            or_(_in_group(shop), and_(m.recipient_user_id.isnot(None), or_(m.sender_user_id == me, m.recipient_user_id == me))),
        ).subquery()
        last_ids = {p: i for p, i in db.query(mine.c.peer, func.max(mine.c.id)).group_by(mine.c.peer)}
        last = {}
        if last_ids:
            found = {r.message_id: to_dict(r, name) for r, name in _rows(db).filter(m.message_id.in_(last_ids.values()))}
            last = {p: found.get(i) for p, i in last_ids.items()}
        unread = dict(
            db.query(mine.c.peer, func.count(mine.c.id))
            .outerjoin(ChatRead, and_(ChatRead.peer_user_id == mine.c.peer, ChatRead.user_id == me,
                                      ChatRead.owner_user_id == shop.owner_id))
            .filter(mine.c.sender != me, mine.c.id > func.coalesce(ChatRead.last_read_id, 0))
            .group_by(mine.c.peer).all()
        )
        return last, unread

    @staticmethod
    def history(db: Session, user_id: int, peer_id: Optional[int], before_id: Optional[int], limit: int) -> Dict[str, Any]:
        shop = shop_of(db, user_id)
        _check_peer(shop, peer_id)
        q = _rows(db).filter(ChatMessage.owner_user_id == shop.owner_id, _in_conversation(shop, peer_id))
        if before_id:
            q = q.filter(ChatMessage.message_id < before_id)
        rows = q.order_by(ChatMessage.message_id.desc()).limit(limit + 1).all()
        page = rows[:limit][::-1]
        ids = [m.message_id for m, _ in page]
        reactions, files = reactions_of(db, ids), attachments_of(db, ids)
        return {"messages": [to_dict(m, name, reactions[m.message_id], files.get(m.message_id)) for m, name in page],
                "has_more": len(rows) > limit}

    @staticmethod
    def send(db: Session, shop: Shop, peer_id: Optional[int], content: str, client_id: str,
             media: Optional[Media] = None) -> Dict[str, Any]:
        """Lưu tin. Cùng client_id thì trả lại tin đã lưu, không tạo tin thứ hai."""
        _check_peer(shop, peer_id)
        name = shop.people[shop.me]
        row = ChatMessage(owner_user_id=shop.owner_id, sender_user_id=shop.me, recipient_user_id=peer_id,
                          client_id=client_id, content=content, created_at=datetime.now().replace(microsecond=0))
        db.add(row)
        try:
            db.flush()
            if media:
                db.add(ChatAttachment(message_id=row.message_id, owner_user_id=shop.owner_id, **asdict(media),
                                      expires_at=row.created_at + timedelta(days=KEEP_DAYS)))
            db.commit()
        except IntegrityError:
            db.rollback()
            row = db.query(ChatMessage).filter_by(sender_user_id=shop.me, client_id=client_id).first()
            if not row:
                raise
            return {**to_dict(row, name, (), attachments_of(db, [row.message_id]).get(row.message_id)), "duplicate": True}
        files = attachments_of(db, [row.message_id]) if media else {}
        return {**to_dict(row, name, (), files.get(row.message_id)), "duplicate": False}

    @staticmethod
    def check_upload(db: Session, shop: Shop, peer_id: Optional[int]) -> int:
        """Được gửi vào cuộc chat này không. Trả về tổng dung lượng tệp của quán đang nằm trên máy chủ."""
        _check_peer(shop, peer_id)
        return int(db.query(func.coalesce(func.sum(ChatAttachment.size), 0)).filter(
            ChatAttachment.owner_user_id == shop.owner_id, ChatAttachment.expires_at > datetime.now()).scalar())

    @staticmethod
    def attachment(db: Session, shop: Shop, message_id: int) -> ChatAttachment:
        """Chỉ người trong cuộc chat mới lấy được tệp."""
        _visible(db, shop, message_id)
        file = db.get(ChatAttachment, message_id)
        if not file:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy tin nhắn này.")
        return file

    @staticmethod
    def mark_read(db: Session, shop: Shop, peer_id: Optional[int], message_id: int) -> None:
        _check_peer(shop, peer_id)
        # Chỉ tính tin có thật trong cuộc chat này
        newest = db.query(func.max(ChatMessage.message_id)).filter(
            ChatMessage.owner_user_id == shop.owner_id, _in_conversation(shop, peer_id),
            ChatMessage.message_id <= message_id).scalar()
        if not newest:
            return
        key = (shop.owner_id, shop.me, peer_id or GROUP)
        for _ in range(2):
            row = db.get(ChatRead, key)
            if row is None:
                db.add(ChatRead(owner_user_id=key[0], user_id=key[1], peer_user_id=key[2], last_read_id=newest))
            elif row.last_read_id < newest:
                row.last_read_id = newest
            try:
                db.commit()
                return
            except IntegrityError:      # hai máy cùng đánh dấu lần đầu
                db.rollback()

    @staticmethod
    def react(db: Session, shop: Shop, message_id: int, reaction: Optional[str], increment: bool = False) -> None:
        """Thả icon vào tin. increment=True: bấm lặp để cộng thêm lượt (tối đa 99). reaction trống = bỏ icon."""
        _visible(db, shop, message_id)
        for _ in range(2):
            row = db.get(ChatReaction, (message_id, shop.me))
            cur_kind, cur_count = _parse_reaction(row.reaction if row else None)
            if increment and reaction:
                next_val = _encode_reaction(reaction, (cur_count + 1) if cur_kind == reaction else 1)
            else:
                next_val = _encode_reaction(reaction, 1)
            if (row.reaction if row else None) == next_val:
                return
            if row is None:
                row = ChatReaction(message_id=message_id, user_id=shop.me, owner_user_id=shop.owner_id)
                db.add(row)
            row.reaction, row.updated_at = next_val, datetime.now()
            try:
                db.commit()
                return
            except IntegrityError:      # hai máy cùng thả lần đầu
                db.rollback()

    @staticmethod
    def recall(db: Session, shop: Shop, message_id: int) -> None:
        """Thu hồi tin nhắn của chính mình. Xóa tệp đính kèm, cảm xúc và đánh dấu thay đổi để các máy cập nhật ngay."""
        m = db.query(ChatMessage).filter_by(message_id=message_id, owner_user_id=shop.owner_id).first()
        if not m:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy tin nhắn này.")
        if m.sender_user_id != shop.me:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Chỉ thu hồi được tin nhắn của chính bạn.")
        if m.content == RECALLED_CONTENT:
            return
        m.content = RECALLED_CONTENT
        att = db.get(ChatAttachment, message_id)
        if att is not None:
            from app.services import chat_media
            chat_media.discard(att.file_name)
            db.delete(att)
        # Xoá cảm xúc hiện có và ghi mốc updated_at trên dòng của người gửi để mọi worker phát sự kiện RECALLED
        now = datetime.now()
        db.query(ChatReaction).filter(ChatReaction.message_id == message_id).update(
            {ChatReaction.reaction: None, ChatReaction.updated_at: now}, synchronize_session=False
        )
        row = db.get(ChatReaction, (message_id, shop.me))
        if row is None:
            db.add(ChatReaction(message_id=message_id, user_id=shop.me, owner_user_id=shop.owner_id, reaction=None, updated_at=now))
        else:
            row.reaction, row.updated_at = None, now
        db.commit()

    @staticmethod
    def reactions_since(db: Session, after: datetime, owner_ids: Iterable[int], limit: int = 500) -> List[Dict[str, Any]]:
        """Các lần đổi icon (hoặc thu hồi tin) từ mốc này."""
        rows = (
            db.query(ChatReaction, ChatMessage).join(ChatMessage, ChatMessage.message_id == ChatReaction.message_id)
            .filter(ChatReaction.owner_user_id.in_(list(owner_ids)), ChatReaction.updated_at >= after)
            .order_by(ChatReaction.updated_at).limit(limit).all()
        )
        return [{
            "key": (r.message_id, r.user_id, r.updated_at), "owner_id": m.owner_user_id, "message_id": m.message_id,
            "sender_id": m.sender_user_id, "recipient_id": m.recipient_user_id,
            "recalled": m.content == RECALLED_CONTENT,
        } for r, m in rows]

    @staticmethod
    def presence(db: Session, user_id: int) -> Dict[str, Any]:
        """Báo mình đang mở app, và xem mọi người trong quán hoạt động lần cuối cách đây bao lâu."""
        shop = shop_of(db, user_id)
        if len(shop.people) < 2:
            return {"tracked": False, "people": []}
        now = datetime.now().replace(microsecond=0)
        row = db.get(ChatPresence, user_id)
        if row is None or now - row.last_seen_at >= timedelta(seconds=PRESENCE_WRITE_SECONDS):
            if row is None:
                db.add(ChatPresence(user_id=user_id, last_seen_at=now))
            else:
                row.last_seen_at = now
            try:
                db.commit()
            except IntegrityError:      # hai máy cùng báo lần đầu
                db.rollback()
        others = [uid for uid in shop.people if uid != user_id]
        seen = db.query(ChatPresence.user_id, ChatPresence.last_seen_at).filter(ChatPresence.user_id.in_(others)).all()
        return {"tracked": True, "people": [
            {"user_id": uid, "seconds_ago": max(int((now - at).total_seconds()), 0)} for uid, at in seen]}

    @staticmethod
    def newest_id(db: Session) -> int:
        return db.query(func.max(ChatMessage.message_id)).scalar() or 0

    @staticmethod
    def since(db: Session, after_id: int, owner_ids: Iterable[int], limit: int = 500) -> List[Dict[str, Any]]:
        rows = (
            _rows(db).filter(ChatMessage.message_id > after_id, ChatMessage.owner_user_id.in_(list(owner_ids)))
            .order_by(ChatMessage.message_id).limit(limit).all()
        )
        return [{**to_dict(m, name), "owner_id": m.owner_user_id} for m, name in rows]
