import csv
import io
import json
import math
import os
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple
from urllib.parse import urlparse

from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, and_

from app.models.voice_record_model import VoiceRecord
from app.models.user_model import User
from app.models.transaction_model import Transaction
from app.models.intent_model import Intent
from app.repositories.admin_voice_repository import AdminVoiceRepository
from app.services.data_lake_service import DataLakeService
from app.services.admin_voice_ai_service import AdminVoiceAiService
from app.services.cloudinary_service import delete_voice_audio_by_url
from app.services.legal_service import training_filter
from app.utils.region_helper import (
    build_user_region_contact,
    canonical_province,
    build_region_sql_condition,
    resolve_region_group,
)
from app.schemas.admin_dataset_schema import (
    AdminDatasetListResponse,
    AdminDatasetItem,
    AdminDatasetPagination,
    AdminDatasetDetailResponse,
    AdminDatasetStorageMeta,
    AdminDatasetSummaryResponse,
    AdminDatasetIngestResponse,
    AdminDatasetLabelRequest,
    AdminDatasetExportTrainingRequest,
    AdminDatasetExportTrainingResponse,
    AdminDatasetMarkTrainedRequest,
    AdminDatasetMarkTrainedResponse,
    AdminDatasetCleanupAudioRequest,
    AdminDatasetCleanupAudioResponse,
    AdminDatasetExportHistoryItem,
    AdminDatasetExportHistoryResponse,
    AdminDatasetExportPreviewResponse,
    AdminDatasetBulkVersionRequest,
    AdminDatasetBulkVersionResponse,
)


class ExportCancelled(Exception):
    """Admin bấm Huỷ trong lúc xuất nền."""


class AdminDatasetService:

    @staticmethod
    def _classify_datalake_tiers(
        record: VoiceRecord,
        llm_data: Dict[str, Any],
        correction: Optional[Dict[str, Any]],
        train_meta: Dict[str, Any],
        intent_fallback: Optional[str] = None,
    ) -> Tuple[str, bool, bool]:
        """
        Trả về (primary_data_type, in_feedback_zone, in_dataset_zone):
        - Tầng 1 (RAW / Bronze): AI chưa tạo được bản nháp dùng được: thiếu thông tin (giá, tên sản phẩm, số lượng...),
          tên mơ hồ / đơn vị sai, nói ngoài các nghiệp vụ hỗ trợ, hoặc chưa có transcript lẫn kết quả AI.
        - Tầng 2 (PROCESSED): AI đã hiểu đủ nhưng người dùng KHÔNG xác nhận (hủy hoặc quá hạn). Lý do khác ngoài danh sách
          trên rơi vào Bronze (mặc định).
        - Tầng 3 (FEEDBACK): người dùng đã bấm xác nhận (giữ nguyên hoặc có tinh chỉnh) HOẶC Admin đã sửa nhãn
          (transcript/intent/entities).
        - Tầng 4 (DATASET / Gold): CHỈ khi Admin đã duyệt nhãn chuẩn (có nhãn Admin hoặc READY/EXPORTED/TRAINED) và có
          transcript + intent cuối cùng, kể cả khi bản ghi đó đồng thời có mặt ở Tầng 3 (FEEDBACK).
          Người dùng bấm xác nhận (có hoặc không tinh chỉnh) chưa đủ: mẫu chờ Admin duyệt nằm ở Tầng 2 (PROCESSED).
        """
        raw_intent = record.intent or intent_fallback or llm_data.get("intent")
        t_status = str(train_meta.get("training_status") or "").upper()
        is_skipped = t_status == "SKIPPED"

        labeled_transcript = train_meta.get("labeled_transcript")
        labeled_intent = train_meta.get("labeled_intent")
        labeled_entities = train_meta.get("labeled_entities")

        has_admin_label = not is_skipped and bool(
            train_meta.get("labeled_at")
            or labeled_transcript
            or labeled_intent
            or labeled_entities is not None
            or t_status in ("READY", "EXPORTED", "TRAINED")
        )
        has_admin_correction = not is_skipped and bool(
            (labeled_transcript and labeled_transcript.strip() != (record.transcript or "").strip())
            or (labeled_intent and labeled_intent != raw_intent)
            or labeled_entities is not None
        )

        is_confirmed = (record.status == "SUCCESS") or (bool(record.transaction_id) and record.status != "FAILED")
        in_feedback = is_confirmed or bool(correction) or has_admin_correction
        final_transcript = (labeled_transcript or record.transcript or "").strip()
        final_intent = labeled_intent or raw_intent
        in_dataset = not is_skipped and bool(has_admin_label and final_transcript and final_intent)

        if in_feedback:
            primary = "FEEDBACK"
        elif in_dataset:
            primary = "DATASET"
        elif AdminDatasetService._is_processed_only(record):
            primary = "PROCESSED"
        else:
            primary = "RAW"

        return primary, in_feedback, in_dataset

    # Câu thông báo lưu trong phiên khi người dùng không xác nhận (nhận biết theo nội dung, không đổi DB)
    _CLOSED_BY_USER_MARKERS = ("quá hạn", "người dùng đã hủy", "người dùng đã huỷ", "người dùng không đồng ý")

    @classmethod
    def _closed_by_user(cls, error_message: Optional[str]) -> bool:
        """Phiên bị đóng vì người dùng hủy / không đồng ý / không xác nhận trong 10 phút (không phải lỗi hiểu câu nói)."""
        msg = str(error_message or "").strip().lower()
        return any(m in msg for m in cls._CLOSED_BY_USER_MARKERS)

    @classmethod
    def _is_processed_only(cls, record: Any) -> bool:
        """
        AI đã hiểu đủ nhưng chưa thành giao dịch được xác nhận: có transcript / kết quả AI và
        (phiên chưa đóng thất bại, hoặc đóng vì người dùng hủy / quá hạn). Thất bại vì lý do khác → Bronze.
        """
        if not (record.transcript or record.llm_output):
            return False
        if str(record.status or "").upper() == "FAILED":
            return cls._closed_by_user(getattr(record, "error_message", None))
        return True

    @classmethod
    def list_dataset(
        cls,
        db: Session,
        page: int = 1,
        limit: int = 20,
        search: Optional[str] = None,
        data_type: Optional[str] = None,
        source_type: Optional[str] = None,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = None,
        training_status: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
    ) -> AdminDatasetListResponse:
        if page < 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="page phải >= 1")
        if limit < 1 or limit > 100:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="limit phải từ 1 đến 100")
        if from_date and to_date and from_date > to_date:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="from không được lớn hơn to")

        # Khi lọc theo data_type (zone) hoặc training_status (registry JSON), cần lọc trong Python trước khi phân trang.
        target_type = data_type.strip().upper() if data_type and data_type.strip() else None
        target_training = training_status.strip().upper() if training_status and training_status.strip() else None
        needs_python_filter = bool(target_type or target_training)
        records, total_count = AdminVoiceRepository.get_voice_records(
            db=db,
            page=1 if needs_python_filter else page,
            limit=10000 if needs_python_filter else limit,
            search=search,
            intent=intent,
            region=region,
            status=status_filter,
            from_date=from_date,
            to_date=to_date,
        )

        registry = DataLakeService.load_training_registry()
        # Nạp theo lô dữ liệu kiểm tra "người dùng đã sửa" (vài truy vấn cho cả trang thay vì 1–3 truy vấn mỗi dòng;
        # khi lọc theo phân loại có thể tới hàng nghìn dòng → trước đây 20–46 giây)
        prefetch = AdminVoiceAiService.prefetch_correction_context(db, [r[0] for r in records])

        # Lượt 1: phân loại + lọc (nhẹ). Lượt 2: chỉ dựng đủ thông tin cho các dòng của trang đang xem.
        matched = []
        for record, user, transaction, intent_name in records:
            llm_data = AdminVoiceAiService._extract_llm_data(record.llm_output)
            correction = AdminVoiceAiService._detect_user_correction(
                llm_data, transaction, db, voice_id=record.voice_id, prefetch=prefetch
            )
            train_meta = DataLakeService.get_training_meta(record.voice_id, registry=registry)

            if target_training and train_meta["training_status"] != target_training:
                continue

            # Phân loại dữ liệu Data Lake (đồng bộ giữa list, detail và xuất Excel)
            classified_type, in_feedback, in_dataset = cls._classify_datalake_tiers(
                record=record,
                llm_data=llm_data,
                correction=correction,
                train_meta=train_meta,
                intent_fallback=intent_name,
            )

            if target_type:
                if target_type == "RAW":
                    matches = classified_type == "RAW"
                elif target_type == "PROCESSED":
                    matches = classified_type == "PROCESSED"
                elif target_type == "FEEDBACK":
                    matches = in_feedback
                elif target_type == "DATASET":
                    matches = in_dataset
                else:
                    matches = classified_type == target_type
                if not matches:
                    continue

            matched.append((record, user, transaction, intent_name, llm_data, train_meta, classified_type, in_feedback))

        if needs_python_filter:
            total_count = len(matched)
            start = (page - 1) * limit
            matched = matched[start : start + limit]

        items: List[AdminDatasetItem] = []
        for record, user, transaction, intent_name, llm_data, train_meta, classified_type, in_feedback in matched:
            storage_meta = DataLakeService.get_storage_meta(record.voice_id, record.created_at)

            resolved_status = record.status or ("SUCCESS" if record.transaction_id else "PROCESSING")

            audio_url = (
                record.audio_path
                if (record.audio_path and record.audio_path.startswith(("http://", "https://")))
                else (f"/api/v1.2/admin/voice-records/{record.voice_id}/audio" if record.audio_path else None)
            )

            from app.ai.token_usage import summary as token_summary
            tok = token_summary(llm_data)

            ai_meta = llm_data.get("_ai_metadata") if isinstance(llm_data.get("_ai_metadata"), dict) else {}
            call_model = None
            if tok and isinstance(tok.get("calls"), list):
                for c in reversed(tok["calls"]):
                    if isinstance(c, dict) and c.get("model"):
                        call_model = c["model"]
                        break
            resolved_model = (
                llm_data.get("model")
                or (ai_meta.get("llm") or {}).get("model")
                or call_model
                or ("whisper-large-v3-turbo" if record.audio_path else None)
            )

            region_meta = build_user_region_contact(user, fallback_region=train_meta.get("labeled_region"))

            items.append(
                AdminDatasetItem(
                    id=record.voice_id,
                    voice_record_id=record.voice_id,
                    data_type=classified_type,
                    source_type="VOICE_PIPELINE",
                    user_id=user.user_id if user else record.user_id,
                    user_name=region_meta["user_name"],
                    user_phone=region_meta["user_phone"],
                    user_email=region_meta["user_email"],
                    store_name=region_meta["store_name"],
                    region=region_meta["region"],
                    region_group=region_meta["region_group"],
                    labeled_region=train_meta.get("labeled_region"),
                    transcript=record.transcript,
                    intent=record.intent or intent_name or llm_data.get("intent"),
                    confidence=float(record.confidence) if record.confidence is not None else None,
                    status=resolved_status,
                    has_correction=in_feedback,
                    audio_url=audio_url,
                    storage_path=storage_meta.get("dataset_path") or storage_meta.get("processed_path"),
                    model=resolved_model,
                    input_tokens=tok["input_tokens"] if tok else None,
                    output_tokens=tok["output_tokens"] if tok else None,
                    total_tokens=tok["total_tokens"] if tok else None,
                    llm_calls=tok["llm_calls"] if tok else None,
                    training_status=train_meta["training_status"],
                    trained_version=train_meta["trained_version"],
                    exported_batch=train_meta["exported_batch"],
                    labeled_transcript=train_meta["labeled_transcript"],
                    labeled_intent=train_meta["labeled_intent"],
                    audio_deleted_at=train_meta["audio_deleted_at"],
                    created_at=record.created_at,
                )
            )

        total_pages = math.ceil(total_count / limit) if total_count > 0 else 0

        return AdminDatasetListResponse(
            items=items,
            pagination=AdminDatasetPagination(
                page=page,
                limit=limit,
                total=total_count,
                total_pages=total_pages,
            ),
        )

    @classmethod
    def get_dataset_detail(cls, db: Session, voice_id: int) -> AdminDatasetDetailResponse:
        row = AdminVoiceRepository.get_voice_record_by_id(db, voice_id)
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy bản ghi dataset với ID: {voice_id}",
            )

        record, user, transaction, intent_name = row
        llm_data = AdminVoiceAiService._extract_llm_data(record.llm_output)
        ai_result = AdminVoiceAiService.get_ai_result(db, voice_id)
        storage_meta = DataLakeService.get_storage_meta(record.voice_id, record.created_at)
        train_meta = DataLakeService.get_training_meta(record.voice_id)

        # Quyết định data_type đồng bộ với list_dataset & xuất Excel
        data_type, _, _ = cls._classify_datalake_tiers(
            record=record,
            llm_data=llm_data,
            correction=ai_result.correction,
            train_meta=train_meta,
            intent_fallback=(ai_result.intent.name if ai_result.intent else intent_name),
        )

        audio_url = None
        if record.audio_path:
            audio_url = record.audio_path if record.audio_path.startswith(("http://", "https://")) else f"/api/v1.2/admin/voice-records/{voice_id}/audio"

        tx_dict = None
        if ai_result.transaction:
            tx_dict = ai_result.transaction.model_dump()

        resolved_status = record.status or ("SUCCESS" if record.transaction_id else "PROCESSING")

        from app.ai.token_usage import summary as token_summary
        tok = token_summary(llm_data)
        processing_dict = ai_result.processing.model_dump()
        if tok:
            processing_dict.update({
                "input_tokens": tok["input_tokens"],
                "output_tokens": tok["output_tokens"],
                "total_tokens": tok["total_tokens"],
                "llm_calls": tok["llm_calls"],
                "token_usage": tok,
            })

        region_meta = build_user_region_contact(user, fallback_region=train_meta.get("labeled_region"))

        return AdminDatasetDetailResponse(
            id=record.voice_id,
            voice_record_id=record.voice_id,
            data_type=data_type,
            source_type="VOICE_PIPELINE",
            status=resolved_status,
            user_id=user.user_id if user else record.user_id,
            user_name=region_meta["user_name"],
            user_phone=region_meta["user_phone"],
            user_email=region_meta["user_email"],
            store_name=region_meta["store_name"],
            region=region_meta["region"],
            region_group=region_meta["region_group"],
            labeled_region=train_meta.get("labeled_region"),
            audio_url=audio_url,
            transcript=record.transcript,
            intent=ai_result.intent.name if ai_result.intent else None,
            entities=ai_result.entities,
            confidence=ai_result.confidence.model_dump(),
            validation=ai_result.validation.model_dump(),
            correction=ai_result.correction,
            transaction=tx_dict,
            processing=processing_dict,
            storage=AdminDatasetStorageMeta(**storage_meta),
            training_status=train_meta["training_status"],
            trained_version=train_meta["trained_version"],
            exported_batch=train_meta["exported_batch"],
            labeled_transcript=train_meta["labeled_transcript"],
            labeled_intent=train_meta["labeled_intent"],
            labeled_entities=train_meta["labeled_entities"],
            label_note=train_meta["label_note"],
            labeled_at=train_meta["labeled_at"],
            exported_at=train_meta["exported_at"],
            trained_at=train_meta["trained_at"],
            audio_deleted_at=train_meta["audio_deleted_at"],
            created_at=record.created_at,
        )

    @classmethod
    def _approved_ids_with_text_and_intent(cls, db: Session, registry: Dict[str, Dict[str, Any]]) -> set:
        """Mẫu Admin đã duyệt nhãn và đủ transcript + intent (nhãn Admin hoặc dữ liệu gốc của phiên voice)."""
        ids = DataLakeService.approved_voice_ids(registry)
        if not ids:
            return set()
        rows = (
            db.query(VoiceRecord.voice_id, VoiceRecord.transcript, VoiceRecord.intent, VoiceRecord.llm_output, Intent.intent_name)
            .outerjoin(Transaction, Transaction.transaction_id == VoiceRecord.transaction_id)
            .outerjoin(Intent, Intent.intent_id == Transaction.intent_id)
            .filter(VoiceRecord.voice_id.in_(ids))
            .all()
        )
        ok = set()
        for vid, transcript, intent, llm_output, intent_name in rows:
            meta = registry.get(str(vid)) or {}
            has_text = bool((meta.get("labeled_transcript") or transcript or "").strip())
            llm_intent = AdminVoiceAiService._extract_llm_data(llm_output).get("intent")
            has_intent = bool(meta.get("labeled_intent") or intent or intent_name or llm_intent)
            if has_text and has_intent:
                ok.add(int(vid))
        return ok

    @classmethod
    def get_summary(cls, db: Session) -> AdminDatasetSummaryResponse:
        total = db.query(func.count(VoiceRecord.voice_id)).scalar() or 0

        # Bronze / Processed / Feedback tính ở dưới (cần hợp các tập id để khớp bộ lọc từng tầng)
        # Một lượt đọc nhẹ các cột cần phân loại; điều kiện giống hệt bộ phân loại ở danh sách.
        tier_rows = db.query(
            VoiceRecord.voice_id,
            VoiceRecord.status,
            VoiceRecord.error_message,
            VoiceRecord.transaction_id,
            VoiceRecord.transcript,
            VoiceRecord.llm_output,
        ).all()
        confirmed_ids = {
            int(r.voice_id)
            for r in tier_rows
            if str(r.status or "").upper() == "SUCCESS"
            or (r.transaction_id is not None and str(r.status or "").upper() != "FAILED")
        }
        processed_only_ids = {int(r.voice_id) for r in tier_rows if cls._is_processed_only(r)}
        all_ids = {int(r.voice_id) for r in tier_rows}

        # Intent distribution
        intent_rows = db.query(VoiceRecord.intent, func.count(VoiceRecord.voice_id))\
            .filter(VoiceRecord.intent.isnot(None))\
            .group_by(VoiceRecord.intent)\
            .all()
        intents_map = {row[0]: row[1] for row in intent_rows if row[0]}

        # Status distribution
        status_rows = db.query(VoiceRecord.status, func.count(VoiceRecord.voice_id))\
            .group_by(VoiceRecord.status)\
            .all()
        status_map = {row[0]: row[1] for row in status_rows if row[0]}

        # Correction count: gộp distinct voice_record_id từ bảng User_Correction + các mẫu Admin đã sửa nhãn trong registry
        from app.models.user_correction_model import UserCorrection
        db_corr_ids = {
            int(r[0])
            for r in db.query(UserCorrection.voice_record_id).filter(UserCorrection.voice_record_id.isnot(None)).distinct().all()
            if r[0] is not None
        }
        registry = DataLakeService.load_training_registry()
        admin_corr_ids = set()
        for vid_str, entry in registry.items():
            if not vid_str.isdigit() or not isinstance(entry, dict):
                continue
            st = str(entry.get("training_status") or "PENDING").upper()
            if st == "SKIPPED":
                continue
            if entry.get("labeled_transcript") or entry.get("labeled_intent") or entry.get("labeled_entities") is not None:
                admin_corr_ids.add(int(vid_str))

        # Feedback = người dùng đã xác nhận (có hoặc không tinh chỉnh) + mẫu có hiệu chỉnh của người dùng / Admin
        feedback_ids = confirmed_ids | db_corr_ids | admin_corr_ids
        corr_count = len(feedback_ids)

        # Gold = chỉ mẫu Admin đã duyệt nhãn (người dùng bấm xác nhận chưa đủ)
        # Chỉ đếm mẫu có transcript + intent cuối cùng (giống bộ lọc tầng Dataset ở danh sách, để bấm thẻ ra đúng số dòng)
        approved_ids = cls._approved_ids_with_text_and_intent(db, registry)
        dataset_count = len(approved_ids)
        # Processed = AI đã xử lý nhưng người dùng không xác nhận (hủy / quá hạn / thiếu thông tin)
        proc_count = len(processed_only_ids - feedback_ids - approved_ids)
        # Bronze = còn lại: AI chưa tạo được bản nháp dùng được (thiếu thông tin, ngoài nghiệp vụ, chưa xử lý được)
        raw_count = len(all_ids - processed_only_ids - feedback_ids - approved_ids)

        # Training status breakdown từ training_registry.json
        training_breakdown: Dict[str, int] = {
            "PENDING": 0,
            "READY": 0,
            "EXPORTED": 0,
            "TRAINED": 0,
            "SKIPPED": 0,
        }
        non_pending_count = 0
        for entry in registry.values():
            st = str((entry or {}).get("training_status") or "PENDING").upper()
            if st in training_breakdown and st != "PENDING":
                training_breakdown[st] += 1
                non_pending_count += 1
        training_breakdown["PENDING"] = max(0, total - non_pending_count)

        # Region breakdown (phân bổ theo khu vực: Huế vs Tỉnh khác & từng tỉnh)
        region_rows = (
            db.query(User.region, func.count(VoiceRecord.voice_id))
            .select_from(VoiceRecord)
            .outerjoin(Transaction, VoiceRecord.transaction_id == Transaction.transaction_id)
            .outerjoin(
                User,
                or_(
                    VoiceRecord.user_id == User.user_id,
                    and_(VoiceRecord.user_id.is_(None), Transaction.user_id == User.user_id),
                ),
            )
            .group_by(User.region)
            .all()
        )
        region_breakdown: Dict[str, int] = {}
        hue_count = 0
        other_region_count = 0
        for reg_val, cnt in region_rows:
            cnt_int = int(cnt or 0)
            clean_reg = canonical_province(reg_val) or "Chưa rõ"
            region_breakdown[clean_reg] = region_breakdown.get(clean_reg, 0) + cnt_int
            grp = resolve_region_group(reg_val)
            if grp == "HUE":
                hue_count += cnt_int
            elif grp == "OTHER":
                other_region_count += cnt_int

        return AdminDatasetSummaryResponse(
            total_records=total,
            raw_count=raw_count,
            processed_count=proc_count,
            correction_count=corr_count,
            dataset_count=dataset_count,
            intents_breakdown=intents_map,
            status_breakdown=status_map,
            training_breakdown=training_breakdown,
            region_breakdown=region_breakdown,
            hue_count=hue_count,
            other_region_count=other_region_count,
        )

    @classmethod
    def ingest_voice_record(cls, db: Session, voice_id: int) -> AdminDatasetIngestResponse:
        row = AdminVoiceRepository.get_voice_record_by_id(db, voice_id)
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy bản ghi voice processing với ID: {voice_id}",
            )
        record, user, transaction, _ = row
        ingest_res = DataLakeService.ingest_record(record, user, transaction, db)

        if not ingest_res.get("success"):
            return AdminDatasetIngestResponse(
                success=False,
                voice_record_id=voice_id,
                storage_paths={},
                message=f"Ingestion thất bại: {ingest_res.get('error')}",
            )

        return AdminDatasetIngestResponse(
            success=True,
            voice_record_id=voice_id,
            storage_paths=ingest_res.get("storage_paths", {}),
            message="Ingestion vào Data Lake thành công",
        )

    @classmethod
    def _query_export_records(
        cls,
        db: Session,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        limit: int = 2000,
        consented_only: bool = True,
    ) -> List[VoiceRecord]:
        if from_date and to_date and from_date > to_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Thời gian bắt đầu (from) không được lớn hơn thời gian kết thúc (to)",
            )

        query = db.query(VoiceRecord)
        region_cond = build_region_sql_condition(User.region, region)
        if region_cond is not None:
            query = (
                query.outerjoin(Transaction, VoiceRecord.transaction_id == Transaction.transaction_id)
                .outerjoin(
                    User,
                    or_(
                        VoiceRecord.user_id == User.user_id,
                        and_(VoiceRecord.user_id.is_(None), Transaction.user_id == User.user_id),
                    ),
                )
                .filter(region_cond)
            )
        norm_status = (status_filter or "").strip().upper()
        if norm_status and norm_status != "ALL":
            query = query.filter(VoiceRecord.status == norm_status)
        if intent and intent.strip():
            query = query.filter(VoiceRecord.intent == intent.strip())
        if from_date:
            query = query.filter(VoiceRecord.created_at >= from_date)
        if to_date:
            query = query.filter(VoiceRecord.created_at <= to_date)

        # Chỉ xuất bản ghi của người đã đồng ý cho huấn luyện AI
        allowed = training_filter(db) if consented_only else None
        if allowed is not None:
            query = query.filter(allowed)

        return query.order_by(VoiceRecord.created_at.desc()).limit(limit).all()

    @staticmethod
    def _load_users_for_records(db: Session, records: List[VoiceRecord]) -> Dict[int, User]:
        """Batch-load User cho từng voice_id (hỗ trợ cả bản ghi liên kết qua Transaction)."""
        if not records:
            return {}
        tx_ids = [r.transaction_id for r in records if not r.user_id and r.transaction_id]
        tx_user_map: Dict[int, int] = {}
        if tx_ids:
            for tx_id, u_id in (
                db.query(Transaction.transaction_id, Transaction.user_id)
                .filter(Transaction.transaction_id.in_(tx_ids))
                .all()
            ):
                if u_id:
                    tx_user_map[tx_id] = u_id

        user_ids = {
            (r.user_id or tx_user_map.get(r.transaction_id))
            for r in records
            if (r.user_id or tx_user_map.get(r.transaction_id))
        }
        if not user_ids:
            return {}

        users = db.query(User).filter(User.user_id.in_(user_ids)).all()
        u_map = {u.user_id: u for u in users}
        voice_user_map: Dict[int, User] = {}
        for r in records:
            uid = r.user_id or tx_user_map.get(r.transaction_id)
            if uid and uid in u_map:
                voice_user_map[r.voice_id] = u_map[uid]
        return voice_user_map

    @classmethod
    def _resolve_model(cls, record: VoiceRecord, llm_data: Dict[str, Any], tok: Optional[Dict[str, Any]]) -> Optional[str]:
        ai_meta = llm_data.get("_ai_metadata") if isinstance(llm_data.get("_ai_metadata"), dict) else {}
        call_model = None
        if tok and isinstance(tok.get("calls"), list):
            for c in reversed(tok["calls"]):
                if isinstance(c, dict) and c.get("model"):
                    call_model = c["model"]
                    break
        return (
            llm_data.get("model")
            or (ai_meta.get("llm") or {}).get("model")
            or call_model
            or ("whisper-large-v3-turbo" if record.audio_path else None)
        )

    EXPORT_CSV_COLUMNS = [
        "dataset_id",
        "voice_record_id",
        "data_type",
        "user_id",
        "user_name",
        "user_contact",
        "region",
        "region_group",
        "audio_file",
        "audio_source",
        "transcript",
        "labeled_transcript",
        "final_transcript",
        "intent",
        "labeled_intent",
        "final_intent",
        "entities",
        "model",
        "confidence",
        "status",
        "training_status",
        "created_at",
    ]

    @classmethod
    def _build_export_row(
        cls,
        r: VoiceRecord,
        registry: Dict[str, Dict[str, Any]],
        db: Optional[Session] = None,
        audio_file: Optional[str] = None,
        user: Optional[User] = None,
        correction_ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from app.ai.token_usage import summary as token_summary

        llm_data = AdminVoiceAiService._extract_llm_data(r.llm_output)
        tok = token_summary(llm_data)
        train_meta = DataLakeService.get_training_meta(r.voice_id, registry=registry)
        region_meta = build_user_region_contact(user, fallback_region=train_meta.get("labeled_region"))
        raw_intent = r.intent or llm_data.get("intent")
        labeled_transcript = train_meta.get("labeled_transcript")
        labeled_intent = train_meta.get("labeled_intent")
        final_entities = (
            train_meta["labeled_entities"]
            if train_meta.get("labeled_entities") is not None
            else (llm_data.get("entities") or {})
        )

        correction = None
        if db is not None:
            correction = AdminVoiceAiService._detect_user_correction(
                llm_data, None, db, voice_id=r.voice_id, prefetch=correction_ctx
            )
        data_type, in_feedback, in_dataset = cls._classify_datalake_tiers(
            record=r,
            llm_data=llm_data,
            correction=correction,
            train_meta=train_meta,
        )

        return {
            "dataset_id": f"DS-{r.voice_id}",
            "voice_record_id": r.voice_id,
            "data_type": data_type,
            "_in_feedback": in_feedback,
            "_in_dataset": in_dataset,
            "user_id": r.user_id or region_meta["user_id"],
            "user_name": region_meta["user_name"],
            "user_contact": region_meta["user_contact"],
            "region": region_meta["region"],
            "region_group": region_meta["region_group_label"],
            "audio_file": audio_file,
            "audio_source": r.audio_path,
            "transcript": r.transcript,
            "labeled_transcript": labeled_transcript,
            "final_transcript": (labeled_transcript or r.transcript or "").strip() or None,
            "intent": raw_intent,
            "labeled_intent": labeled_intent,
            "final_intent": labeled_intent or raw_intent,
            "entities": final_entities,
            "model": cls._resolve_model(r, llm_data, tok),
            "confidence": float(r.confidence) if r.confidence is not None else None,
            "status": r.status,
            "training_status": train_meta.get("training_status") or "PENDING",
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }

    @classmethod
    def _rows_to_xlsx_bytes(cls, rows: List[Dict[str, Any]]) -> bytes:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment

        wb = Workbook()
        # Xóa sheet mặc định
        wb.remove(wb.active)

        sheets_spec = [
            ("Tong_Hop", rows),
            ("1_RAW", [r for r in rows if r.get("audio_source") or r.get("data_type") == "RAW"]),
            ("2_PROCESSED", [r for r in rows if r.get("transcript") or r.get("data_type") == "PROCESSED"]),
            ("3_FEEDBACK", [r for r in rows if r.get("_in_feedback") or r.get("data_type") == "FEEDBACK"]),
            ("4_DATASET", [r for r in rows if r.get("_in_dataset") or r.get("data_type") == "DATASET"]),
            ("5_Khu_Vuc_Hue", [r for r in rows if r.get("region_group") == "Huế"]),
            ("6_Tinh_Khac", [r for r in rows if r.get("region_group") == "Tỉnh khác"]),
        ]

        header_font = Font(bold=True, color="0F172A")
        header_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
        link_font = Font(color="1D4ED8", underline="single")
        col_widths = {
            "dataset_id": 12,
            "voice_record_id": 15,
            "data_type": 13,
            "user_id": 12,
            "user_name": 22,
            "user_contact": 30,
            "region": 22,
            "region_group": 14,
            "audio_file": 24,
            "audio_source": 36,
            "transcript": 42,
            "labeled_transcript": 42,
            "final_transcript": 42,
            "intent": 18,
            "labeled_intent": 18,
            "final_intent": 18,
            "entities": 38,
            "model": 24,
            "confidence": 12,
            "status": 14,
            "training_status": 16,
            "created_at": 22,
        }

        for sheet_name, sheet_rows in sheets_spec:
            ws = wb.create_sheet(title=sheet_name)
            ws.append(cls.EXPORT_CSV_COLUMNS)
            ws.freeze_panes = "A2"

            for col_idx, col_name in enumerate(cls.EXPORT_CSV_COLUMNS, start=1):
                cell = ws.cell(row=1, column=col_idx)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = Alignment(vertical="center")
                col_letter = cell.column_letter
                ws.column_dimensions[col_letter].width = col_widths.get(col_name, 16)

            for row_idx, row in enumerate(sheet_rows, start=2):
                values = []
                for col_name in cls.EXPORT_CSV_COLUMNS:
                    val = row.get(col_name)
                    if isinstance(val, (dict, list)):
                        val = json.dumps(val, ensure_ascii=False)
                    values.append("" if val is None else val)
                ws.append(values)

                # Gắn hyperlink cho cột audio_file (mở trực tiếp file trong thư mục audio/)
                audio_file_val = row.get("audio_file")
                if audio_file_val:
                    af_col = cls.EXPORT_CSV_COLUMNS.index("audio_file") + 1
                    af_cell = ws.cell(row=row_idx, column=af_col)
                    af_cell.hyperlink = str(audio_file_val)
                    af_cell.font = link_font

                # Gắn hyperlink cho cột audio_source nếu là URL
                audio_src_val = row.get("audio_source")
                if isinstance(audio_src_val, str) and audio_src_val.startswith(("http://", "https://")):
                    as_col = cls.EXPORT_CSV_COLUMNS.index("audio_source") + 1
                    as_cell = ws.cell(row=row_idx, column=as_col)
                    as_cell.hyperlink = audio_src_val
                    as_cell.font = link_font

            if sheet_rows:
                ws.auto_filter.ref = ws.dimensions

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()

    @classmethod
    def _rows_to_csv_bytes(cls, rows: List[Dict[str, Any]]) -> bytes:
        text_buf = io.StringIO()
        writer = csv.DictWriter(text_buf, fieldnames=cls.EXPORT_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            flat = dict(row)
            if isinstance(flat.get("entities"), (dict, list)):
                flat["entities"] = json.dumps(flat["entities"], ensure_ascii=False)
            for k in cls.EXPORT_CSV_COLUMNS:
                if flat.get(k) is None:
                    flat[k] = ""
            writer.writerow(flat)
        return text_buf.getvalue().encode("utf-8-sig")

    @classmethod
    def _resolve_admin_name(cls, db: Session, admin_user_id: Optional[int]) -> Optional[str]:
        if not admin_user_id:
            return None
        user = db.query(User).filter(User.user_id == admin_user_id).first()
        if not user:
            return f"Admin #{admin_user_id}"
        return user.full_name or user.email or f"Admin #{admin_user_id}"

    @classmethod
    def export_dataset(
        cls,
        db: Session,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        limit: int = 2000,
        record_history: bool = False,
        admin_user_id: Optional[int] = None,
        filename: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        records = cls._query_export_records(
            db=db,
            intent=intent,
            region=region,
            status_filter=status_filter if status_filter is not None else "SUCCESS",
            from_date=from_date,
            to_date=to_date,
            limit=limit,
        )
        registry = DataLakeService.load_training_registry()
        voice_users = cls._load_users_for_records(db, records)
        correction_ctx = AdminVoiceAiService.prefetch_correction_context(db, records)
        dataset = [
            cls._build_export_row(
                r, registry=registry, db=db, user=voice_users.get(r.voice_id), correction_ctx=correction_ctx
            )
            for r in records
        ]

        history_id: Optional[str] = None
        if record_history and dataset:
            entry = DataLakeService.append_export_history({
                "export_type": "CSV",
                "filename": filename or f"voicecash_dataset_{datetime.now().strftime('%Y-%m-%d')}.csv",
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "status_filter": (status_filter or "ALL").upper(),
                "intent_filter": intent or None,
                "include_audio": False,
                "record_count": len(dataset),
                "audio_count": 0,
                "voice_ids": [int(r.voice_id) for r in records],
                "exported_by_id": admin_user_id,
                "exported_by_name": cls._resolve_admin_name(db, admin_user_id),
            })
            history_id = entry["id"]

        return dataset, history_id

    @staticmethod
    def _fetch_audio_bytes(voice_id: int, audio_path: str) -> Tuple[int, Optional[str], Optional[bytes]]:
        path = (audio_path or "").strip()
        if not path:
            return voice_id, None, None
        try:
            if path.startswith(("http://", "https://")):
                parsed = urlparse(path)
                ext = os.path.splitext(parsed.path)[1].lower()
                if not ext or len(ext) > 6:
                    ext = ".m4a"
                req = urllib.request.Request(path, headers={"User-Agent": "VoiceCashBook-Admin-Export/1.0"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = resp.read()
                return voice_id, f"audio/voice_{voice_id}{ext}", data
            if os.path.isfile(path):
                ext = os.path.splitext(path)[1].lower() or ".m4a"
                with open(path, "rb") as f:
                    data = f.read()
                return voice_id, f"audio/voice_{voice_id}{ext}", data
        except Exception:
            return voice_id, None, None
        return voice_id, None, None

    @classmethod
    def export_bundle_zip(
        cls,
        db: Session,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = "ALL",
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        include_audio: bool = True,
        limit: int = 2000,
        admin_user_id: Optional[int] = None,
        filename: Optional[str] = None,
    ) -> Tuple[bytes, int, int, Optional[str]]:
        records = cls._query_export_records(
            db=db,
            intent=intent,
            region=region,
            status_filter=status_filter,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
        )

        downloaded_audio: Dict[int, Tuple[str, bytes]] = {}
        if include_audio and records:
            audio_jobs = [(r.voice_id, r.audio_path) for r in records if r.audio_path]
            if audio_jobs:
                with ThreadPoolExecutor(max_workers=24) as pool:
                    futures = [pool.submit(cls._fetch_audio_bytes, vid, ap) for vid, ap in audio_jobs]
                    for fut in as_completed(futures):
                        vid, rel_name, content = fut.result()
                        if rel_name and content:
                            downloaded_audio[vid] = (rel_name, content)

        registry = DataLakeService.load_training_registry()
        voice_users = cls._load_users_for_records(db, records)
        correction_ctx = AdminVoiceAiService.prefetch_correction_context(db, records)
        dataset: List[Dict[str, Any]] = []
        for r in records:
            audio_entry = downloaded_audio.get(r.voice_id)
            dataset.append(
                cls._build_export_row(
                    r,
                    registry=registry,
                    db=db,
                    audio_file=audio_entry[0] if audio_entry else None,
                    user=voice_users.get(r.voice_id),
                    correction_ctx=correction_ctx,
                )
            )

        xlsx_bytes = cls._rows_to_xlsx_bytes(dataset)

        if include_audio:
            csv_bytes = cls._rows_to_csv_bytes(dataset)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("dataset.xlsx", xlsx_bytes)
                zf.writestr("dataset.csv", csv_bytes)
                zf.writestr("dataset.json", json.dumps(dataset, ensure_ascii=False, indent=2))
                for rel_name, content in downloaded_audio.values():
                    zf.writestr(rel_name, content, compress_type=zipfile.ZIP_STORED)
            out_bytes = buf.getvalue()
            export_type = "ZIP_WITH_VOICE"
            default_fname = f"voicecash_dataset_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        else:
            out_bytes = xlsx_bytes
            export_type = "XLSX"
            default_fname = f"voicecash_dataset_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

        history_id: Optional[str] = None
        if dataset:
            entry = DataLakeService.append_export_history({
                "export_type": export_type,
                "filename": filename or default_fname,
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "status_filter": (status_filter or "ALL").upper(),
                "intent_filter": intent or None,
                "include_audio": include_audio,
                "record_count": len(dataset),
                "audio_count": len(downloaded_audio),
                "voice_ids": [int(r.voice_id) for r in records],
                "exported_by_id": admin_user_id,
                "exported_by_name": cls._resolve_admin_name(db, admin_user_id),
            })
            history_id = entry["id"]

        return out_bytes, len(dataset), len(downloaded_audio), history_id

    @classmethod
    def export_bundle_to_file(
        cls,
        db: Session,
        out_path: str,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = "ALL",
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        include_audio: bool = True,
        limit: int = 2000,
        admin_user_id: Optional[int] = None,
        filename: Optional[str] = None,
        on_progress: Optional[Any] = None,
        is_cancelled: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Giống export_bundle_zip nhưng ghi thẳng ra file trên đĩa (dùng cho xuất nền).

        Audio tải về đến đâu ghi vào zip đến đó, không giữ cả gói trong RAM.
        on_progress(phase, done, total) báo tiến độ; is_cancelled() trả True thì dừng
        (ném ExportCancelled, file dở dang do bên gọi xoá)."""

        def report(phase: str, done: int, total: int) -> None:
            if on_progress:
                on_progress(phase, done, total)

        def check_cancel() -> None:
            if is_cancelled and is_cancelled():
                raise ExportCancelled()

        report("query", 0, 0)
        records = cls._query_export_records(
            db=db,
            intent=intent,
            region=region,
            status_filter=status_filter,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
        )
        check_cancel()

        zf: Optional[zipfile.ZipFile] = None
        audio_names: Dict[int, str] = {}
        try:
            if include_audio:
                zf = zipfile.ZipFile(out_path, mode="w", compression=zipfile.ZIP_DEFLATED)
                audio_jobs = [(r.voice_id, r.audio_path) for r in records if r.audio_path]
                total_audio = len(audio_jobs)
                report("audio", 0, total_audio)
                if audio_jobs:
                    pool = ThreadPoolExecutor(max_workers=16)
                    try:
                        futures = [pool.submit(cls._fetch_audio_bytes, vid, ap) for vid, ap in audio_jobs]
                        for done, fut in enumerate(as_completed(futures), start=1):
                            check_cancel()
                            vid, rel_name, content = fut.result()
                            if rel_name and content:
                                zf.writestr(rel_name, content, compress_type=zipfile.ZIP_STORED)
                                audio_names[vid] = rel_name
                            report("audio", done, total_audio)
                    finally:
                        # Huỷ giữa chừng: bỏ các lượt tải chưa chạy, không chờ chúng
                        pool.shutdown(wait=False, cancel_futures=True)

            registry = DataLakeService.load_training_registry()
            voice_users = cls._load_users_for_records(db, records)
            correction_ctx = AdminVoiceAiService.prefetch_correction_context(db, records)
            dataset: List[Dict[str, Any]] = []
            total_rows = len(records)
            report("rows", 0, total_rows)
            for i, r in enumerate(records, start=1):
                if i % 50 == 0:
                    check_cancel()
                    report("rows", i, total_rows)
                dataset.append(
                    cls._build_export_row(
                        r,
                        registry=registry,
                        db=db,
                        audio_file=audio_names.get(r.voice_id),
                        user=voice_users.get(r.voice_id),
                        correction_ctx=correction_ctx,
                    )
                )
            report("rows", total_rows, total_rows)
            check_cancel()

            report("file", 0, 0)
            xlsx_bytes = cls._rows_to_xlsx_bytes(dataset)
            check_cancel()
            if zf is not None:
                zf.writestr("dataset.xlsx", xlsx_bytes)
                zf.writestr("dataset.csv", cls._rows_to_csv_bytes(dataset))
                zf.writestr("dataset.json", json.dumps(dataset, ensure_ascii=False, indent=2))
                zf.close()
                zf = None
            else:
                with open(out_path, "wb") as f:
                    f.write(xlsx_bytes)
        finally:
            if zf is not None:
                zf.close()

        history_id: Optional[str] = None
        if dataset:
            entry = DataLakeService.append_export_history({
                "export_type": "ZIP_WITH_VOICE" if include_audio else "XLSX",
                "filename": filename or os.path.basename(out_path),
                "from_date": from_date.isoformat() if from_date else None,
                "to_date": to_date.isoformat() if to_date else None,
                "status_filter": (status_filter or "ALL").upper(),
                "intent_filter": intent or None,
                "include_audio": include_audio,
                "record_count": len(dataset),
                "audio_count": len(audio_names),
                "voice_ids": [int(r.voice_id) for r in records],
                "exported_by_id": admin_user_id,
                "exported_by_name": cls._resolve_admin_name(db, admin_user_id),
            })
            history_id = entry["id"]

        return {
            "record_count": len(dataset),
            "audio_count": len(audio_names),
            "history_id": history_id,
            "voice_ids": [int(r.voice_id) for r in records],
        }

    @classmethod
    def preview_export_count(
        cls,
        db: Session,
        intent: Optional[str] = None,
        region: Optional[str] = None,
        status_filter: Optional[str] = "ALL",
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
    ) -> AdminDatasetExportPreviewResponse:
        if from_date and to_date and from_date > to_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Thời gian bắt đầu (from) không được lớn hơn thời gian kết thúc (to)",
            )

        base_q = db.query(VoiceRecord)
        region_cond = build_region_sql_condition(User.region, region)
        if region_cond is not None:
            base_q = (
                base_q.outerjoin(Transaction, VoiceRecord.transaction_id == Transaction.transaction_id)
                .outerjoin(
                    User,
                    or_(
                        VoiceRecord.user_id == User.user_id,
                        and_(VoiceRecord.user_id.is_(None), Transaction.user_id == User.user_id),
                    ),
                )
                .filter(region_cond)
            )
        norm_status = (status_filter or "").strip().upper()
        if norm_status and norm_status != "ALL":
            base_q = base_q.filter(VoiceRecord.status == norm_status)
        if intent and intent.strip():
            base_q = base_q.filter(VoiceRecord.intent == intent.strip())
        if from_date:
            base_q = base_q.filter(VoiceRecord.created_at >= from_date)
        if to_date:
            base_q = base_q.filter(VoiceRecord.created_at <= to_date)

        allowed = training_filter(db)
        if allowed is not None:
            base_q = base_q.filter(allowed)

        total_records = base_q.with_entities(func.count(VoiceRecord.voice_id)).scalar() or 0
        audio_records = (
            base_q.filter(VoiceRecord.audio_path.isnot(None), VoiceRecord.audio_path != "")
            .with_entities(func.count(VoiceRecord.voice_id))
            .scalar()
            or 0
        )
        cloudinary_audio_records = (
            base_q.filter(VoiceRecord.audio_path.like("%cloudinary.com%"))
            .with_entities(func.count(VoiceRecord.voice_id))
            .scalar()
            or 0
        )

        return AdminDatasetExportPreviewResponse(
            total_records=int(total_records),
            audio_records=int(audio_records),
            cloudinary_audio_records=int(cloudinary_audio_records),
        )

    @classmethod
    def list_export_history(cls, limit: int = 50) -> AdminDatasetExportHistoryResponse:
        items, total = DataLakeService.list_export_history(limit=limit)
        return AdminDatasetExportHistoryResponse(
            items=[AdminDatasetExportHistoryItem(**it) for it in items],
            total=total,
        )

    @classmethod
    def update_label(
        cls,
        db: Session,
        voice_id: int,
        payload: AdminDatasetLabelRequest,
    ) -> AdminDatasetDetailResponse:
        row = AdminVoiceRepository.get_voice_record_by_id(db, voice_id)
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy bản ghi dataset với ID: {voice_id}",
            )

        if payload.training_status:
            norm = payload.training_status.strip().upper()
            if norm not in DataLakeService.VALID_TRAINING_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"training_status không hợp lệ: {payload.training_status}",
                )

        DataLakeService.update_training_label(
            voice_id=voice_id,
            labeled_transcript=payload.labeled_transcript,
            labeled_intent=payload.labeled_intent,
            labeled_entities=payload.labeled_entities,
            labeled_region=payload.labeled_region,
            training_status=payload.training_status,
            trained_version=payload.trained_version,
            label_note=payload.label_note,
        )
        return cls.get_dataset_detail(db=db, voice_id=voice_id)

    @classmethod
    def export_training_batch(
        cls,
        db: Session,
        payload: AdminDatasetExportTrainingRequest,
        admin_user_id: Optional[int] = None,
    ) -> AdminDatasetExportTrainingResponse:
        registry = DataLakeService.load_training_registry()
        allowed_statuses = {s.strip().upper() for s in payload.include_statuses if s and s.strip()}
        if not allowed_statuses:
            allowed_statuses = {"READY"}

        records, _ = AdminVoiceRepository.get_voice_records(
            db=db,
            page=1,
            limit=max(payload.limit, 2000),
            condition=training_filter(db),
        )

        exported_items: List[Dict[str, Any]] = []
        exported_ids: List[int] = []
        seen_texts = set()

        for record, user, transaction, intent_name in records:
            if len(exported_items) >= payload.limit:
                break

            train_meta = DataLakeService.get_training_meta(record.voice_id, registry=registry)
            region_meta = build_user_region_contact(user, fallback_region=train_meta.get("labeled_region"))
            t_status = train_meta["training_status"]

            # Không xuất lại các mẫu đã TRAINED hoặc SKIPPED trừ khi người dùng chủ động yêu cầu
            if t_status in ("TRAINED", "SKIPPED") and t_status not in allowed_statuses:
                continue

            llm_data = AdminVoiceAiService._extract_llm_data(record.llm_output)
            correction = AdminVoiceAiService._detect_user_correction(llm_data, transaction, db, voice_id=record.voice_id)
            is_success = (record.status == "SUCCESS") or (bool(record.transaction_id) and record.status != "FAILED")

            eligible = t_status in allowed_statuses
            if not eligible and payload.include_unlabeled_success and t_status == "PENDING":
                eligible = bool(correction or is_success)

            if not eligible:
                continue

            # Thứ tự ưu tiên nhãn chuẩn: Admin gán nhãn > User sửa (feedback) > AI ban đầu
            final_transcript = (train_meta["labeled_transcript"] or record.transcript or "").strip()
            if not final_transcript:
                continue

            final_intent = train_meta["labeled_intent"] or record.intent or intent_name or llm_data.get("intent")
            if not final_intent:
                continue

            if train_meta["labeled_entities"] is not None:
                final_entities = train_meta["labeled_entities"]
            else:
                base_entities = dict(llm_data.get("entities") or {})
                if isinstance(correction, dict):
                    corr_dict = correction.get("correction") if isinstance(correction.get("correction"), dict) else {}
                    for k, v in corr_dict.items():
                        if v is not None:
                            base_entities[k] = v
                final_entities = base_entities

            norm_key = final_transcript.lower()
            if norm_key in seen_texts:
                continue
            seen_texts.add(norm_key)

            item = {
                "voice_record_id": record.voice_id,
                "user_id": record.user_id or region_meta["user_id"],
                "region": region_meta["region"],
                "region_group": region_meta["region_group_label"],
                "transcript": final_transcript,
                "intent": final_intent,
                "entities": final_entities,
                "source": "ADMIN_LABEL" if train_meta["labeled_at"] else ("FEEDBACK" if correction else "DATASET"),
                "batch_name": payload.batch_name.strip(),
            }
            exported_items.append(item)
            exported_ids.append(record.voice_id)

        if payload.mark_as_exported and exported_ids:
            DataLakeService.bulk_update_training_status(
                voice_ids=exported_ids,
                training_status="EXPORTED",
                batch_or_version=payload.batch_name.strip(),
            )

        if exported_ids:
            DataLakeService.append_export_history({
                "export_type": "TRAINING_JSONL",
                "filename": f"voicecash_train_{payload.batch_name.strip()}_{datetime.now().strftime('%Y-%m-%d')}.jsonl",
                "status_filter": ",".join(sorted(allowed_statuses)),
                "include_audio": False,
                "record_count": len(exported_items),
                "audio_count": 0,
                "voice_ids": exported_ids,
                "exported_by_id": admin_user_id,
                "exported_by_name": cls._resolve_admin_name(db, admin_user_id),
            })

        jsonl_str = "\n".join(json.dumps(it, ensure_ascii=False) for it in exported_items)
        return AdminDatasetExportTrainingResponse(
            batch_name=payload.batch_name.strip(),
            count=len(exported_items),
            voice_ids=exported_ids,
            jsonl=jsonl_str,
            items=exported_items,
        )

    @classmethod
    def mark_batch_trained(
        cls,
        db: Session,
        payload: AdminDatasetMarkTrainedRequest,
    ) -> AdminDatasetMarkTrainedResponse:
        registry = DataLakeService.load_training_registry()
        target_ids: List[int] = []

        if payload.voice_ids:
            target_ids = [int(v) for v in payload.voice_ids if int(v) > 0]
        else:
            batch_filter = payload.exported_batch.strip() if payload.exported_batch else None
            for vid_str, entry in registry.items():
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("training_status") or "").upper() != "EXPORTED":
                    continue
                if batch_filter and entry.get("exported_batch") != batch_filter:
                    continue
                try:
                    target_ids.append(int(vid_str))
                except ValueError:
                    continue

        if not target_ids:
            return AdminDatasetMarkTrainedResponse(
                success=False,
                trained_version=payload.trained_version.strip(),
                updated_count=0,
                voice_ids=[],
                audio_cleanup=None,
                message="Không tìm thấy mẫu nào đang ở trạng thái EXPORTED để chốt đã train.",
            )

        updated = DataLakeService.bulk_update_training_status(
            voice_ids=target_ids,
            training_status="TRAINED",
            batch_or_version=payload.trained_version.strip(),
        )

        cleanup_res = None
        if payload.delete_cloudinary_audio:
            cleanup_obj = cls.cleanup_trained_audio(
                db=db,
                payload=AdminDatasetCleanupAudioRequest(
                    include_skipped=False,
                    voice_ids=target_ids,
                ),
            )
            cleanup_res = cleanup_obj.model_dump()

        return AdminDatasetMarkTrainedResponse(
            success=True,
            trained_version=payload.trained_version.strip(),
            updated_count=updated,
            voice_ids=target_ids,
            audio_cleanup=cleanup_res,
            message=f"Đã chốt {updated} mẫu sang trạng thái TRAINED ({payload.trained_version.strip()}).",
        )

    @classmethod
    def bulk_assign_version(
        cls,
        db: Session,
        payload: AdminDatasetBulkVersionRequest,
    ) -> AdminDatasetBulkVersionResponse:
        norm_status = (payload.training_status or "TRAINED").strip().upper()
        if norm_status not in DataLakeService.VALID_TRAINING_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"training_status không hợp lệ: {payload.training_status}",
            )

        version = payload.version.strip()
        target_ids: List[int] = []

        if payload.voice_ids:
            target_ids = sorted({int(v) for v in payload.voice_ids if int(v) > 0})
        else:
            if not payload.from_date and not payload.to_date:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Vui lòng chọn ít nhất 1 bản ghi hoặc chọn khoảng ngày (Từ ngày / Đến ngày).",
                )
            records = cls._query_export_records(
                db=db,
                intent=payload.intent,
                status_filter=payload.status or "ALL",
                from_date=payload.from_date,
                to_date=payload.to_date,
                limit=5000,
                consented_only=False,  # chỉ gán nhãn phiên bản, không xuất dữ liệu ra ngoài
            )
            target_ids = [int(r.voice_id) for r in records]

        if not target_ids:
            return AdminDatasetBulkVersionResponse(
                success=False,
                version=version,
                training_status=norm_status,
                updated_count=0,
                voice_ids=[],
                message="Không tìm thấy bản ghi nào phù hợp để phân loại phiên bản.",
            )

        updated = DataLakeService.bulk_update_training_status(
            voice_ids=target_ids,
            training_status=norm_status,
            batch_or_version=version,
        )

        return AdminDatasetBulkVersionResponse(
            success=True,
            version=version,
            training_status=norm_status,
            updated_count=updated,
            voice_ids=target_ids,
            message=f"Đã phân loại {updated} bản ghi vào phiên bản {version} ({norm_status}).",
        )

    @classmethod
    def cleanup_trained_audio(
        cls,
        db: Session,
        payload: AdminDatasetCleanupAudioRequest,
    ) -> AdminDatasetCleanupAudioResponse:
        registry = DataLakeService.load_training_registry()
        eligible_statuses = {"TRAINED", "SKIPPED"} if payload.include_skipped else {"TRAINED"}
        target_versions = {
            v.strip().lower() for v in (payload.versions or []) if isinstance(v, str) and v.strip()
        }

        if payload.voice_ids:
            candidate_ids = [int(v) for v in payload.voice_ids if int(v) > 0]
        else:
            candidate_ids = []
            for vid_str, entry in registry.items():
                if not isinstance(entry, dict):
                    continue
                st = str(entry.get("training_status") or "").upper()
                entry_ver = str(entry.get("trained_version") or entry.get("exported_batch") or "").strip().lower()

                if target_versions:
                    matched = entry_ver in target_versions
                else:
                    matched = st in eligible_statuses

                if matched:
                    try:
                        candidate_ids.append(int(vid_str))
                    except ValueError:
                        continue

        if not candidate_ids:
            return AdminDatasetCleanupAudioResponse(
                success=True,
                processed=0,
                deleted=0,
                skipped=0,
                failed=0,
                voice_ids=[],
                message="Không có mẫu đã train/bỏ qua nào cần dọn audio.",
            )

        records = (
            db.query(VoiceRecord)
            .filter(VoiceRecord.voice_id.in_(candidate_ids))
            .all()
        )

        deleted = 0
        skipped = 0
        failed = 0
        deleted_ids: List[int] = []
        records_to_delete: List[VoiceRecord] = []

        for rec in records:
            audio_url = (rec.audio_path or "").strip()
            if audio_url and "cloudinary.com" in audio_url:
                res = delete_voice_audio_by_url(audio_url)
                if not res.get("success") and not res.get("skipped"):
                    failed += 1
                    continue
            elif audio_url and os.path.isfile(audio_url):
                try:
                    os.remove(audio_url)
                except Exception:
                    pass

            DataLakeService.delete_record_files(rec.voice_id, rec.created_at)
            records_to_delete.append(rec)
            deleted_ids.append(rec.voice_id)

        if deleted_ids:
            from app.models.user_correction_model import UserCorrection
            db.query(UserCorrection).filter(
                UserCorrection.voice_record_id.in_(deleted_ids)
            ).delete(synchronize_session=False)

            for rec in records_to_delete:
                db.delete(rec)
            db.commit()

            DataLakeService.remove_training_entries(deleted_ids)
            deleted = len(deleted_ids)

        if payload.export_history_id and deleted > 0:
            DataLakeService.mark_export_history_audio_deleted(payload.export_history_id, deleted)

        return AdminDatasetCleanupAudioResponse(
            success=True,
            processed=len(records),
            deleted=deleted,
            skipped=skipped,
            failed=failed,
            voice_ids=deleted_ids,
            message=f"Đã xóa hoàn toàn {deleted}/{len(records)} bản ghi dữ liệu & audio (lỗi: {failed}).",
        )
