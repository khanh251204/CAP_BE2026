import logging
from typing import Optional, Dict, Any
from sqlalchemy.orm import Session
from app.models.voice_record_model import VoiceRecord

logger = logging.getLogger(__name__)


def create_voice_record(
    db: Session,
    user_id: Optional[int] = None,
    audio_url: Optional[str] = None,
    transcript: Optional[str] = None,
    llm_output: Optional[Dict[str, Any]] = None,
    confidence: Optional[float] = None,
    processing_time: Optional[float] = None,
    intent: Optional[str] = None,
    status: str = "PROCESSING",
    error_message: Optional[str] = None,
    transaction_id: Optional[int] = None
) -> VoiceRecord:
    valid_user_id = None
    if user_id is not None:
        from app.models.user_model import User
        if db.query(User.user_id).filter(User.user_id == user_id).first():
            valid_user_id = user_id

    valid_tx_id = None
    if transaction_id is not None:
        from app.models.transaction_model import Transaction
        if db.query(Transaction.transaction_id).filter(Transaction.transaction_id == transaction_id).first():
            valid_tx_id = transaction_id

    # Trạng thái thành công chỉ khi đã có transaction_id xác nhận; ngược lại là PROCESSING
    record_status = status
    if valid_tx_id is not None and record_status == "PROCESSING":
        record_status = "SUCCESS"

    record = VoiceRecord(
        user_id=valid_user_id,
        transaction_id=valid_tx_id,
        audio_path=audio_url,
        transcript=transcript,
        intent=intent,
        status=record_status,
        confidence=confidence,
        processing_time=processing_time,
        error_message=error_message,
        llm_output=llm_output
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    # Ingest Data Lake Foundation (Decoupled, lỗi Data Lake không làm hỏng transaction nghiệp vụ)
    try:
        from app.services.data_lake_service import DataLakeService
        DataLakeService.ingest_record_background(record.voice_id)
    except Exception:
        pass

    return record


def link_voice_record_to_transaction(
    db: Session,
    voice_id: int,
    transaction_id: Optional[int],
    user_id: Optional[int] = None,
    status: str = "SUCCESS",
    final_intent: Optional[str] = None,
) -> bool:
    """
    Liên kết VoiceRecord với Transaction sau khi người dùng bấm xác nhận đồng ý giao dịch.
    Trạng thái được cập nhật thành SUCCESS (Thành công) và đồng bộ sang Data Lake.
    """
    query = db.query(VoiceRecord).filter(VoiceRecord.voice_id == voice_id)
    if user_id is not None:
        query = query.filter((VoiceRecord.user_id == user_id) | (VoiceRecord.user_id.is_(None)))
    
    record = query.first()
    if not record:
        return False

    if transaction_id is not None:
        record.transaction_id = transaction_id
    record.status = status
    if final_intent and not record.intent:
        record.intent = final_intent
    if user_id is not None and not record.user_id:
        record.user_id = user_id

    # Đảm bảo Transaction có input_method = 'VOICE' vì giao dịch phát sinh từ voice record
    from app.models.transaction_model import Transaction
    tx = db.query(Transaction).filter(Transaction.transaction_id == transaction_id).first() if transaction_id else None
    if tx and tx.input_method != "VOICE":
        tx.input_method = "VOICE"

    db.commit()

    # Cập nhật Data Lake snapshot sau khi giao dịch được xác nhận thành công
    try:
        from app.services.data_lake_service import DataLakeService
        DataLakeService.ingest_record_background(voice_id, transaction_id=transaction_id)
    except Exception:
        pass

    return True


def mark_voice_record_rejected(
    db: Session,
    voice_id: int,
    user_id: Optional[int] = None,
    reason: Optional[str] = "Người dùng không đồng ý xác nhận giao dịch"
) -> bool:
    """
    Đánh dấu bản ghi khi người dùng không đồng ý / từ chối / hủy bỏ giao dịch.
    Trạng thái cập nhật thành FAILED và đồng bộ sang Data Lake.
    """
    query = db.query(VoiceRecord).filter(VoiceRecord.voice_id == voice_id)
    if user_id is not None:
        query = query.filter((VoiceRecord.user_id == user_id) | (VoiceRecord.user_id.is_(None)))

    record = query.first()
    if not record:
        return False

    record.status = "FAILED"
    record.error_message = reason
    db.commit()

    try:
        from app.services.data_lake_service import DataLakeService
        DataLakeService.ingest_record_background(voice_id)
    except Exception:
        pass

    return True


def create_live_voice_record(user_id: int, transcript: str) -> Optional[int]:
    """
    Bản web thu trực tiếp qua WebSocket không có bước STT HTTP nên chưa có Voice_Record (âm thanh gắn sau, qua voice_upload_queue).
    Tạo bản ghi từ câu đã nghe để phiên vẫn được theo dõi (trạng thái, thời gian, Data Lake). Lỗi thì trả None, không chặn luồng chính.
    """
    try:
        from app.configs.database import SessionLocal
        with SessionLocal() as db:
            record = create_voice_record(
                db=db, user_id=user_id, audio_url=None, transcript=(transcript or "").strip() or None,
                status="PROCESSING",
            )
            return record.voice_id
    except Exception as exc:
        logger.warning(f"Không tạo được Voice_Record cho phiên thu trực tiếp: {exc}")
        return None


def get_accessible_voice_id(db: Session, voice_id: Optional[int], user_id: int) -> Optional[int]:
    """voice_id do client gửi lên: chỉ dùng được khi bản ghi là của chính user (hoặc chưa có chủ), không thì None."""
    if not voice_id:
        return None
    owned = db.query(VoiceRecord.voice_id).filter(
        VoiceRecord.voice_id == voice_id,
        (VoiceRecord.user_id == user_id) | (VoiceRecord.user_id.is_(None)),
    ).first()
    return voice_id if owned else None


def apply_agent_result(
    voice_id: int,
    user_id: int,
    result: Dict[str, Any],
    nlp_elapsed_s: float,
    route_elapsed_s: Optional[float] = None,
    client_timing: Optional[Dict[str, float]] = None,
    agent_steps: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Ghi kết quả phân tích của AI (ý định, thời gian, token, trạng thái) vào Voice_Record.
    route_elapsed_s: thời gian cả yêu cầu /agent/messages ở server (gồm tạo bản ghi, lưu bản nháp...), không chỉ riêng LLM.
    client_timing: số đo từ app (ms): mở mic, kết nối, chờ chữ... để thấy phần người dùng thật sự chờ.
    """
    try:
        from app.configs.database import SessionLocal
        with SessionLocal() as db_session:
            # voice_id do client gửi lên: chỉ được sửa bản ghi của chính mình (hoặc bản ghi chưa có chủ)
            v_rec = db_session.query(VoiceRecord).filter(
                VoiceRecord.voice_id == voice_id,
                (VoiceRecord.user_id == user_id) | (VoiceRecord.user_id.is_(None)),
            ).first()
            if v_rec:
                v_rec.intent = result.get("intent")
                # Lưu riêng thời gian STT ban đầu để không bị cộng đúp nếu gọi lại với cùng voice_id
                prev_llm = v_rec.llm_output if isinstance(v_rec.llm_output, dict) else {}
                prev_timing = prev_llm.get("_pipeline_timing") if isinstance(prev_llm.get("_pipeline_timing"), dict) else {}
                # stt_s = None: phiên thu trực tiếp (web) không qua STT HTTP nên không có số STT riêng → để trống, không ghi 0
                if "stt_s" in prev_timing:
                    stt_s = float(prev_timing["stt_s"]) if prev_timing["stt_s"] is not None else None
                elif v_rec.processing_time is not None:
                    raw_pt = float(v_rec.processing_time)
                    stt_s = (raw_pt / 1000.0) if raw_pt > 100.0 else raw_pt
                else:
                    stt_s = None

                total_pipeline_s = round((stt_s or 0.0) + nlp_elapsed_s, 3)
                v_rec.processing_time = total_pipeline_s

                # Cộng dồn token với lần phân tích ở bước STT trước đó (cùng giao dịch)
                from app.ai.token_usage import merge_usage
                merged_llm = merge_usage(v_rec.llm_output, result.get("analysis"))
                if isinstance(merged_llm, dict):
                    merged_llm["_pipeline_timing"] = {
                        "stt_s": round(stt_s, 3) if stt_s is not None else None,
                        "nlp_s": round(nlp_elapsed_s, 3),
                        "total_s": total_pipeline_s,
                        "stt_ms": int(round(stt_s * 1000)) if stt_s is not None else None,
                        "nlp_ms": int(round(nlp_elapsed_s * 1000)),
                        "total_ms": int(round(total_pipeline_s * 1000)),
                    }
                    if route_elapsed_s is not None:
                        merged_llm["_pipeline_timing"]["route_ms"] = int(round(route_elapsed_s * 1000))
                    # Tinh chỉnh lại câu không gửi số đo mới: giữ số của lần nói đầu
                    client = client_timing or prev_timing.get("client")
                    if client:
                        merged_llm["_pipeline_timing"]["client"] = dict(client)
                    if agent_steps:
                        # config / normalize / llm / handler (ms), số truy vấn + thời gian DB, phần trước Agent.run
                        merged_llm["_pipeline_timing"]["steps"] = dict(agent_steps)
                v_rec.llm_output = merged_llm
                if not v_rec.user_id:
                    v_rec.user_id = user_id
                mcp_res = result.get("mcp_result") if isinstance(result, dict) else None
                if not result.get("success") or (
                    isinstance(mcp_res, dict)
                    and (mcp_res.get("success") is False or mcp_res.get("status") in ("error", "need_information"))
                ):
                    v_rec.status = "FAILED"
                    err_msg = (mcp_res.get("message") if isinstance(mcp_res, dict) else None) or result.get("message")
                    if err_msg:
                        v_rec.error_message = str(err_msg)
                elif (
                    isinstance(mcp_res, dict)
                    and mcp_res.get("status") != "waiting_confirmation"
                    and mcp_res.get("success") is True
                ):
                    v_rec.status = "SUCCESS"
                db_session.commit()
    except Exception as ex:
        logger.warning(f"Lỗi cập nhật VoiceRecord analysis: {ex}")


def voice_record_exists(voice_id: int) -> bool:
    from app.configs.database import SessionLocal

    with SessionLocal() as db:
        return db.query(VoiceRecord.voice_id).filter(VoiceRecord.voice_id == voice_id).first() is not None


def set_voice_record_audio_path(voice_id: int, audio_url: str) -> None:
    """Gắn đường dẫn file ghi âm sau khi tải lên xong (chạy nền)."""
    from app.configs.database import SessionLocal

    with SessionLocal() as db:
        record = db.query(VoiceRecord).filter(VoiceRecord.voice_id == voice_id).first()
        if record:
            record.audio_path = audio_url
            db.commit()


def mark_voice_record_failed_bg(voice_id: int, user_id: int, reason: str) -> None:
    """Đánh dấu một VoiceRecord còn PROCESSING sang FAILED (dùng trong background task)."""
    from app.configs.database import SessionLocal

    try:
        with SessionLocal() as db:
            record = (
                db.query(VoiceRecord)
                .filter(
                    VoiceRecord.voice_id == voice_id,
                    VoiceRecord.user_id == user_id,
                    VoiceRecord.status == "PROCESSING",
                )
                .first()
            )
            if record:
                record.status = "FAILED"
                record.error_message = reason
                db.commit()
    except Exception as ex:
        logger.warning(f"Lỗi cập nhật VoiceRecord {voice_id} sang FAILED: {ex}")


def heal_voice_record_from_transaction(db: Session, rec: VoiceRecord, window_seconds: int = 900) -> bool:
    """
    Phiên còn PROCESSING nhưng người dùng ĐÃ xác nhận (có giao dịch VOICE tạo sau phiên, chưa gắn với phiên nào):
    gắn lại và chuyển SUCCESS thay vì để rơi vào "Quá hạn không xác nhận".
    Chỉ gắn khi giao dịch tạo trước phiên ghi âm kế tiếp của cùng người dùng (tránh gắn nhầm khi ghi liên tiếp).
    Trả True nếu đã gắn.
    """
    from datetime import timedelta
    from sqlalchemy import exists
    from app.models.transaction_model import Transaction

    if not rec.user_id or not rec.created_at:
        return False

    next_voice_at = (
        db.query(VoiceRecord.created_at)
        .filter(VoiceRecord.user_id == rec.user_id, VoiceRecord.created_at > rec.created_at)
        .order_by(VoiceRecord.created_at.asc())
        .limit(1)
        .scalar()
    )
    upper = rec.created_at + timedelta(seconds=window_seconds)
    if next_voice_at is not None and next_voice_at < upper:
        upper = next_voice_at

    tx = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == rec.user_id,
            Transaction.input_method == "VOICE",
            Transaction.created_at >= rec.created_at,
            Transaction.created_at < upper,
            ~exists().where(VoiceRecord.transaction_id == Transaction.transaction_id),
        )
        .order_by(Transaction.created_at.asc())
        .first()
    )
    if not tx:
        return False
    rec.transaction_id = tx.transaction_id
    rec.status = "SUCCESS"
    rec.error_message = None
    return True


def expire_stale_processing_records(ttl_seconds: int = 600) -> int:
    """
    Chuyển các Voice_Record kẹt ở PROCESSING quá TTL (mặc định 10 phút — khớp TTL Redis)
    sang FAILED để Admin không hiện cảnh báo phiên chờ ảo.
    """
    from datetime import datetime, timedelta
    from app.configs.database import SessionLocal

    cutoff = datetime.now() - timedelta(seconds=ttl_seconds)
    with SessionLocal() as db:
        rows = (
            db.query(VoiceRecord)
            .filter(
                VoiceRecord.status == "PROCESSING",
                VoiceRecord.created_at < cutoff,
            )
            .all()
        )
        if not rows:
            return 0
        expired = 0
        for rec in rows:
            try:
                if heal_voice_record_from_transaction(db, rec):
                    logger.warning(
                        "[PendingVoiceCleanup] Phiên %s đã có giao dịch %s nhưng chưa được gắn: gắn lại, đặt SUCCESS.",
                        rec.voice_id, rec.transaction_id,
                    )
                    continue
            except Exception as ex:
                logger.warning("[PendingVoiceCleanup] Không đối chiếu được giao dịch cho phiên %s: %s", rec.voice_id, ex)
            rec.status = "FAILED"
            if not rec.error_message:
                rec.error_message = "Quá hạn 10 phút không xác nhận"
            expired += 1
        db.commit()
        return expired


class PendingVoiceCleanupScheduler:
    """Chạy nền định kỳ (mỗi 5 phút) tự đóng các Voice_Record kẹt PROCESSING quá 10 phút."""

    _is_running = False
    _task = None
    _interval_seconds = 300

    @classmethod
    def start(cls):
        import asyncio

        if cls._is_running:
            return
        cls._is_running = True
        cls._task = asyncio.create_task(cls._loop())
        logger.info("[PendingVoiceCleanupScheduler] Started (interval=%ss).", cls._interval_seconds)

    @classmethod
    def stop(cls):
        cls._is_running = False
        if cls._task:
            cls._task.cancel()

    @classmethod
    async def _loop(cls):
        import asyncio

        await asyncio.sleep(20)
        while cls._is_running:
            try:
                expired = await asyncio.to_thread(expire_stale_processing_records, 600)
                if expired > 0:
                    logger.info("[PendingVoiceCleanup] Đã đóng %s phiên PROCESSING quá hạn 10 phút.", expired)
            except asyncio.CancelledError:
                break
            except Exception as ex:
                logger.warning("[PendingVoiceCleanupScheduler] Lỗi dọn phiên quá hạn: %s", ex)
            await asyncio.sleep(cls._interval_seconds)
