"""
Quản lý điều khoản: các bản nháp / đã đăng, và ai đồng ý mục đích nào.

Chưa đăng bản "Dữ liệu giọng nói" nào (hoặc DB chưa có bảng) thì mọi thứ chạy như trước khi có tính năng này.
Đăng rồi: phải đồng ý VOICE_PROCESSING mới ghi âm được, và chỉ bản ghi có VOICE_TRAINING mới xuất đi huấn luyện.
"""
import logging
import pathlib
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from fastapi import Depends, HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id
from app.models.legal_document_model import LegalConsent, LegalDocument
from app.models.store_member_model import StoreMember
from app.models.transaction_model import Transaction
from app.models.user_model import User
from app.models.voice_record_model import VoiceRecord

logger = logging.getLogger(__name__)

VOICE_DATA = "VOICE_DATA"
VOICE_PROCESSING, VOICE_TRAINING = "VOICE_PROCESSING", "VOICE_TRAINING"
DRAFT, PUBLISHED = "DRAFT", "PUBLISHED"
VOICE_CONSENT_REQUIRED = "VOICE_CONSENT_REQUIRED"

DOC_TYPES: Dict[str, Dict[str, Any]] = {
    VOICE_DATA: {"label": "Dữ liệu giọng nói", "purposes": (VOICE_PROCESSING, VOICE_TRAINING)},
    "PRIVACY": {"label": "Chính sách quyền riêng tư", "purposes": ()},
    "TERMS": {"label": "Điều khoản dịch vụ", "purposes": ()},
}
_VOICE_TEMPLATE = pathlib.Path(__file__).resolve().parents[1] / "legal" / "dieu_khoan_du_lieu_giong_noi.md"
# "[email]", "[12]": chỗ còn trống. Không tính link Markdown "[chữ](địa chỉ)"
_BLANK = re.compile(r"\[[^\]\n]*\](?!\()")
_NO_TABLE = (OperationalError, ProgrammingError)

# Chữ tạm khi đang nói gọi mỗi giây một lần: nhớ người đã đồng ý trong chốc lát để khỏi hỏi DB liên tục
_GRANT_TTL = 60.0
_granted_until: Dict[int, float] = {}


def _fail(code: int, message: str) -> HTTPException:
    return HTTPException(code, message)


def _type(doc_type: str) -> Dict[str, Any]:
    if doc_type not in DOC_TYPES:
        raise _fail(404, "Không có loại điều khoản này.")
    return DOC_TYPES[doc_type]


def _get(db: Session, document_id: int) -> LegalDocument:
    doc = db.get(LegalDocument, document_id)
    if not doc:
        raise _fail(404, "Không tìm thấy bản điều khoản.")
    return doc


def _draft(db: Session, document_id: int) -> LegalDocument:
    doc = _get(db, document_id)
    if doc.status != DRAFT:
        raise _fail(409, "Bản đã đăng không sửa hay xóa được. Hãy tạo bản mới.")
    return doc


def current(db: Session, doc_type: str) -> Optional[LegalDocument]:
    """Bản đang áp dụng."""
    return (db.query(LegalDocument)
            .filter(LegalDocument.doc_type == doc_type, LegalDocument.status == PUBLISHED,
                    LegalDocument.effective_at <= datetime.now())
            .order_by(LegalDocument.effective_at.desc(), LegalDocument.document_id.desc()).first())


def _current_or_none(db: Session, doc_type: str) -> Optional[LegalDocument]:
    try:
        return current(db, doc_type)
    except _NO_TABLE as e:
        db.rollback()
        logger.warning("[Legal] Chưa đọc được bảng Legal_Document, tạm bỏ qua: %s", type(e).__name__)
        return None


def view(doc: LegalDocument, content: bool = True) -> Dict[str, Any]:
    out = {k: getattr(doc, k) for k in ("document_id", "doc_type", "version", "title", "change_note", "effective_at")}
    if content:
        out["content"] = doc.content
    return out


# ---------------------------------------------------------------- Người dùng
def public_document(db: Session, doc_type: str) -> Dict[str, Any]:
    _type(doc_type)
    doc = _current_or_none(db, doc_type)
    if not doc:
        raise _fail(404, "Nội dung này chưa được đăng.")
    return view(doc)


def _answers(db: Session, user_id: int, document_id: int) -> Dict[str, bool]:
    rows = (db.query(LegalConsent).filter(LegalConsent.user_id == user_id, LegalConsent.document_id == document_id)
            .order_by(LegalConsent.consent_id).all())
    return {r.purpose: bool(r.granted) for r in rows}


def my_consent(db: Session, user_id: int, doc_type: str) -> Dict[str, Any]:
    """required = False: chưa đăng bản nào, app không cần hỏi."""
    purposes = _type(doc_type)["purposes"]
    doc = _current_or_none(db, doc_type)
    if not doc or not purposes:
        return {"required": False, "document": view(doc) if doc else None, "answered": False, "grants": {}}
    answers = _answers(db, user_id, doc.document_id)
    return {"required": True, "document": view(doc), "answered": bool(answers),
            "grants": {p: answers.get(p, False) for p in purposes}}


def save_consent(db: Session, user_id: int, doc_type: str, document_id: int, grants: Dict[str, bool]) -> Dict[str, Any]:
    purposes = _type(doc_type)["purposes"]
    if not grants or any(p not in purposes for p in grants):
        raise _fail(422, "Mục đích không hợp lệ.")
    doc = current(db, doc_type)
    if not doc or doc.document_id != document_id:
        raise _fail(409, "Điều khoản vừa có bản mới. Bạn mở lại để xem rồi chọn nhé.")
    before = _answers(db, user_id, document_id)
    wanted = dict(grants)
    # Không cho xử lý giọng nói thì cũng không còn cho huấn luyện
    if doc_type == VOICE_DATA and not wanted.get(VOICE_PROCESSING, before.get(VOICE_PROCESSING, False)):
        wanted[VOICE_TRAINING] = False
    now = datetime.now()
    for purpose, granted in wanted.items():
        if before.get(purpose) != granted:
            db.add(LegalConsent(user_id=user_id, document_id=document_id, purpose=purpose, granted=granted, created_at=now))
    db.commit()
    _granted_until.pop(user_id, None)
    return my_consent(db, user_id, doc_type)


def has_voice_consent(db: Session, user_id: int) -> bool:
    doc = _current_or_none(db, VOICE_DATA)
    return doc is None or _answers(db, user_id, doc.document_id).get(VOICE_PROCESSING, False)


def _refused() -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, {
        "code": VOICE_CONSENT_REQUIRED,
        "message": "Bạn chưa đồng ý điều khoản dữ liệu giọng nói. Mở Cài đặt, Quyền riêng tư để xem và chọn. "
                   "Nếu không thấy mục này, bạn cập nhật ứng dụng nhé.",
    })


def require_voice_consent(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)) -> None:
    if not has_voice_consent(db, user_id):
        raise _refused()


def require_voice_consent_cached(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)) -> None:
    if _granted_until.get(user_id, 0) > time.monotonic():
        return
    require_voice_consent(db, user_id)
    _granted_until[user_id] = time.monotonic() + _GRANT_TTL


# ---------------------------------------------------------------- Dữ liệu huấn luyện
def _training_user_ids(db: Session, document_id: int) -> Set[int]:
    latest = (select(func.max(LegalConsent.consent_id))
              .where(LegalConsent.document_id == document_id, LegalConsent.purpose == VOICE_TRAINING)
              .group_by(LegalConsent.user_id))
    rows = db.query(LegalConsent.user_id).filter(LegalConsent.consent_id.in_(latest), LegalConsent.granted.is_(True)).all()
    allowed = {r[0] for r in rows}
    # Bản ghi của nhân viên lưu dưới user_id của chủ, không tách được giọng ai: còn một người chưa đồng ý thì bỏ cả quán
    members = db.query(StoreMember.owner_user_id, StoreMember.user_id).filter(StoreMember.status == "ACTIVE").all()
    allowed -= {owner for owner, member in members if member not in allowed}
    return allowed


def training_filter(db: Session):
    """Điều kiện SQL trên Voice_Record: chỉ bản ghi được phép xuất đi huấn luyện. None = chưa đăng điều khoản, không lọc."""
    doc = _current_or_none(db, VOICE_DATA)
    if doc is None:
        return None
    ids = _training_user_ids(db, doc.document_id)
    return or_(
        VoiceRecord.user_id.in_(ids),
        and_(VoiceRecord.user_id.is_(None),
             VoiceRecord.transaction_id.in_(select(Transaction.transaction_id).where(Transaction.user_id.in_(ids)))),
    )


def training_filter(db: Session):
    """Điều kiện SQL trên Voice_Record: chỉ bản ghi được phép xuất đi huấn luyện. None = chưa đăng điều khoản, không lọc."""
    doc = _current_or_none(db, VOICE_DATA)
    if doc is None:
        return None
    ids = _training_user_ids(db, doc.document_id)
    return or_(
        VoiceRecord.user_id.in_(ids),
        and_(VoiceRecord.user_id.is_(None),
             VoiceRecord.transaction_id.in_(select(Transaction.transaction_id).where(Transaction.user_id.in_(ids)))),
    )


# ---------------------------------------------------------------- Quản trị
def admin_list(db: Session) -> Dict[str, Any]:
    docs = db.query(LegalDocument).order_by(LegalDocument.document_id.desc()).all()
    live = {t: d.document_id for t in DOC_TYPES if (d := current(db, t))}
    now = datetime.now()

    def state(d: LegalDocument) -> str:
        if d.status == DRAFT:
            return "DRAFT"
        if live.get(d.doc_type) == d.document_id:
            return "CURRENT"
        return "SCHEDULED" if d.effective_at > now else "REPLACED"

    return {
        "types": [{"code": c, "label": t["label"], "current_id": live.get(c)} for c, t in DOC_TYPES.items()],
        "documents": [{**view(d), "state": state(d), "published_at": d.published_at, "updated_at": d.updated_at,
                       "blanks": _BLANK.findall(d.content)} for d in docs],
    }


def _apply(doc: LegalDocument, data: Dict[str, Any]) -> None:
    for field in ("version", "title", "content"):
        if data.get(field) is not None:
            value = data[field].strip()
            if not value:
                raise _fail(422, "Số hiệu, tên và nội dung không được để trống.")
            setattr(doc, field, value)
    if "change_note" in data:
        doc.change_note = (data["change_note"] or "").strip() or None
    doc.updated_at = datetime.now()


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _fail(409, "Số hiệu này đã có. Hãy đặt số khác.")


def create_draft(db: Session, admin_id: int, doc_type: str, version: str, title: Optional[str] = None,
                 content: Optional[str] = None, change_note: Optional[str] = None) -> Dict[str, Any]:
    """Không gửi nội dung thì lấy từ bản đang áp dụng, chưa có thì lấy bản soạn sẵn."""
    label = _type(doc_type)["label"]
    base = current(db, doc_type)
    if content is None:
        if base:
            content = base.content
        elif doc_type == VOICE_DATA:
            content = _VOICE_TEMPLATE.read_text(encoding="utf-8")
        else:
            content = f"# {label}\n\n[Nội dung]"
    now = datetime.now()
    doc = LegalDocument(doc_type=doc_type, status=DRAFT, created_by=admin_id, created_at=now, updated_at=now)
    _apply(doc, {"version": version, "title": title or (base.title if base else label), "content": content, "change_note": change_note})
    db.add(doc)
    _commit(db)
    return view(doc)


def update_draft(db: Session, document_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
    doc = _draft(db, document_id)
    _apply(doc, data)
    _commit(db)
    return view(doc)


def delete_draft(db: Session, document_id: int) -> None:
    db.delete(_draft(db, document_id))
    db.commit()


def publish(db: Session, admin_id: int, document_id: int, effective_at: Optional[datetime]) -> Dict[str, Any]:
    doc = _draft(db, document_id)
    blanks = _BLANK.findall(doc.content)
    if blanks:
        raise _fail(422, "Còn chỗ chưa điền: " + ", ".join(dict.fromkeys(blanks)))
    now = datetime.now()
    if effective_at and effective_at.tzinfo:
        effective_at = effective_at.astimezone().replace(tzinfo=None)
    # Không cho lùi ngày: người dùng chưa từng thấy bản này trước lúc đăng
    doc.effective_at = max(effective_at or now, now)
    doc.status, doc.published_at, doc.published_by, doc.updated_at = PUBLISHED, now, admin_id, now
    db.commit()
    _granted_until.clear()
    return view(doc)


def admin_consents(db: Session, page: int, limit: int, search: Optional[str]) -> Dict[str, Any]:
    """Mỗi người một dòng kèm mọi lần chọn, người chọn gần nhất lên đầu."""
    q = db.query(LegalConsent.user_id, func.max(LegalConsent.consent_id).label("last_id")).join(User, User.user_id == LegalConsent.user_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        q = q.filter(or_(User.full_name.like(term), User.email.like(term), User.phone_number.like(term)))
    q = q.group_by(LegalConsent.user_id)
    total = q.count()
    ids = [r[0] for r in q.order_by(func.max(LegalConsent.consent_id).desc()).offset((page - 1) * limit).limit(limit).all()]
    users = {u.user_id: u for u in db.query(User).filter(User.user_id.in_(ids)).all()}
    history: Dict[int, List[Dict[str, Any]]] = {i: [] for i in ids}
    rows = (db.query(LegalConsent, LegalDocument).join(LegalDocument, LegalDocument.document_id == LegalConsent.document_id)
            .filter(LegalConsent.user_id.in_(ids)).order_by(LegalConsent.consent_id.desc()).all())
    for c, d in rows:
        history[c.user_id].append({"consent_id": c.consent_id, "doc_type": d.doc_type, "document_id": d.document_id,
                                   "version": d.version, "purpose": c.purpose, "granted": c.granted, "created_at": c.created_at})
    doc = current(db, VOICE_DATA)
    counts = {p: 0 for p in DOC_TYPES[VOICE_DATA]["purposes"]}
    if doc:
        latest = (select(func.max(LegalConsent.consent_id)).where(LegalConsent.document_id == doc.document_id)
                  .group_by(LegalConsent.user_id, LegalConsent.purpose))
        counts.update(db.query(LegalConsent.purpose, func.count(LegalConsent.consent_id))
                      .filter(LegalConsent.consent_id.in_(latest), LegalConsent.granted.is_(True))
                      .group_by(LegalConsent.purpose).all())
    return {
        "current_version": doc.version if doc else None, "granted_counts": counts,
        "items": [{"user_id": i, "full_name": users[i].full_name, "email": users[i].email,
                   "grants": _latest(history[i], doc), "history": history[i]} for i in ids],
        "total": total, "page": page, "limit": limit,
    }


def _latest(history: List[Dict[str, Any]], doc: Optional[LegalDocument]) -> Dict[str, bool]:
    out: Dict[str, bool] = {}
    for h in history:
        if doc and h["document_id"] == doc.document_id:
            out.setdefault(h["purpose"], h["granted"])
    return out
