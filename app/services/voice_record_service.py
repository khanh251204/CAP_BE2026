from typing import Optional, Dict, Any
from sqlalchemy.orm import Session
from app.models.voice_record_model import VoiceRecord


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

    try:
        from app.services.websocket_manager import trigger_admin_update
        trigger_admin_update(
            scope="voice",
            action="voice_created",
            detail={"voice_id": record.voice_id, "user_id": record.user_id, "status": record.status, "intent": record.intent},
        )
    except Exception:
        pass

    return record


def update_voice_record_audio_url(voice_id: int, audio_url: str) -> bool:
    """Gắn URL âm thanh sau khi upload Cloudinary thành công và đẩy sự kiện realtime cho Admin."""
    from app.configs.database import SessionLocal
    from app.services.data_lake_service import DataLakeService

    with SessionLocal() as db:
        rec = db.query(VoiceRecord).filter(VoiceRecord.voice_id == voice_id).first()
        if rec is None:
            return False
        rec.audio_path = audio_url
        db.commit()
        db.refresh(rec)
        try:
            DataLakeService.ingest_record_background(voice_id)
        except Exception:
            pass
        try:
            from app.services.websocket_manager import trigger_admin_update
            trigger_admin_update(
                scope="voice",
                action="voice_audio_uploaded",
                detail={"voice_id": voice_id, "user_id": rec.user_id},
            )
        except Exception:
            pass
    return True


def get_accessible_voice_id(db: Session, voice_id: Optional[int], user_id: int) -> Optional[int]:
    """voice_id do client gửi lên: chỉ dùng được khi bản ghi là của chính user (hoặc chưa có chủ), không thì None."""
    if not voice_id:
        return None
    owned = db.query(VoiceRecord.voice_id).filter(
        VoiceRecord.voice_id == voice_id,
        (VoiceRecord.user_id == user_id) | (VoiceRecord.user_id.is_(None)),
    ).first()
    return voice_id if owned else None


def update_voice_record_analysis(voice_id: int, current_user_id: int, result: Dict[str, Any]) -> bool:
    """Cập nhật intent, token_usage và trạng thái VoiceRecord sau bước phân tích Agent, kèm bắn realtime cho Admin."""
    from app.configs.database import SessionLocal
    from app.ai.token_usage import merge_usage

    with SessionLocal() as db_session:
        # voice_id do client gửi lên: chỉ được sửa bản ghi của chính mình (hoặc bản ghi chưa có chủ)
        v_rec = db_session.query(VoiceRecord).filter(
            VoiceRecord.voice_id == voice_id,
            (VoiceRecord.user_id == current_user_id) | (VoiceRecord.user_id.is_(None)),
        ).first()
        if not v_rec:
            return False
        v_rec.intent = result.get("intent")
        v_rec.llm_output = merge_usage(v_rec.llm_output, result.get("analysis"))
        if not v_rec.user_id:
            v_rec.user_id = current_user_id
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
        try:
            from app.services.websocket_manager import trigger_admin_update
            trigger_admin_update(
                scope="voice",
                action="voice_analyzed",
                detail={"voice_id": voice_id, "user_id": v_rec.user_id, "intent": v_rec.intent, "status": v_rec.status},
            )
        except Exception:
            pass
    return True


def link_voice_record_to_transaction(
    db: Session,
    voice_id: int,
    transaction_id: int,
    user_id: Optional[int] = None,
    status: str = "SUCCESS"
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

    record.transaction_id = transaction_id
    record.status = status
    if user_id is not None and not record.user_id:
        record.user_id = user_id

    # Đảm bảo Transaction có input_method = 'VOICE' vì giao dịch phát sinh từ voice record
    from app.models.transaction_model import Transaction
    tx = db.query(Transaction).filter(Transaction.transaction_id == transaction_id).first()
    if tx and tx.input_method != "VOICE":
        tx.input_method = "VOICE"

    db.commit()

    # Cập nhật Data Lake snapshot sau khi giao dịch được xác nhận thành công
    try:
        from app.services.data_lake_service import DataLakeService
        DataLakeService.ingest_record_background(voice_id, transaction_id=transaction_id)
    except Exception:
        pass

    try:
        from app.services.websocket_manager import trigger_admin_update
        trigger_admin_update(
            scope="voice",
            scopes=["voice", "datasets", "transactions", "dashboard"],
            action="voice_confirmed",
            detail={"voice_id": voice_id, "transaction_id": transaction_id, "user_id": record.user_id, "status": status},
        )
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

    try:
        from app.services.websocket_manager import trigger_admin_update
        trigger_admin_update(
            scope="voice",
            action="voice_rejected",
            detail={"voice_id": voice_id, "user_id": record.user_id, "status": "FAILED"},
        )
    except Exception:
        pass

    return True
