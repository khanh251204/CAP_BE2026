import os
import threading
from pathlib import Path
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session
from app.models.voice_record_model import VoiceRecord
from app.models.user_model import User
from app.models.transaction_model import Transaction

logger = logging.getLogger(__name__)


class DataLakeService:
    """
    Data Lake Foundation / Prototype Service cho Capstone 1.
    Quản lý lưu trữ tệp và dữ liệu nghiên cứu AI độc lập với MySQL:
      - raw/voice/: Tham chiếu tệp ghi âm gốc và metadata thô
      - processed/ai_result/: Snapshot kết quả phân tích AI (Transcript, Intent, Entities)
      - feedback/correction/: Dữ liệu hiệu chỉnh từ người dùng (Human-in-the-loop)
      - dataset/: Bộ dữ liệu tổng hợp phục vụ AI Evaluation & Research
    """

    BASE_DIR = os.getenv("DATA_LAKE_PATH", "data_lake")

    @classmethod
    def get_base_dir(cls) -> str:
        base = cls.BASE_DIR
        if not os.path.isabs(base):
            base = os.path.abspath(base)
        return base

    @classmethod
    def init_storage(cls) -> None:
        """Đảm bảo các thư mục vùng (zones) trong Data Lake được khởi tạo."""
        base = cls.get_base_dir()
        zones = [
            os.path.join(base, "raw", "voice"),
            os.path.join(base, "processed", "ai_result"),
            os.path.join(base, "feedback", "correction"),
            os.path.join(base, "dataset"),
        ]
        for z in zones:
            os.makedirs(z, exist_ok=True)

    # ------------------------------------------------------------------ Hóa đơn quét (OCR)
    @classmethod
    def _write_json(cls, zone: Tuple[str, str], scan_id: str, payload: Dict[str, Any]) -> str:
        """data_lake/<zone>/invoice/<ngày>/<scan_id>.json, trả đường dẫn tương đối."""
        folder = os.path.join(cls.get_base_dir(), *zone, datetime.now().strftime("%Y-%m-%d"))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{scan_id}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
        return os.path.relpath(path, cls.get_base_dir()).replace("\\", "/")

    @classmethod
    def ingest_invoice_scan(cls, user_id: int, image: Any, result: Dict[str, Any]) -> None:
        """Ảnh phiếu (raw) và kết quả máy đọc (processed). Hỏng thì chỉ ghi cảnh báo, không làm hỏng lượt quét."""
        scan_id = result.get("scan_id")
        if not scan_id:
            return
        try:
            meta = {"scan_id": scan_id, "user_id": user_id, "created_at": datetime.now().isoformat()}
            raw_path = cls._write_json(("raw", "invoice"), scan_id, {**meta, "image": f"{scan_id}.jpg", "data_classification": "RAW_SOURCE"})
            image.convert("RGB").save(os.path.join(cls.get_base_dir(), os.path.dirname(raw_path), f"{scan_id}.jpg"), "JPEG", quality=85)
            cls._write_json(("processed", "invoice"), scan_id, {
                **meta, "status": result.get("status"), "review_reasons": result.get("review_reasons") or [],
                "ocr": result.get("ocr"), "receipt": result.get("receipt"), "data_classification": "PROCESSED_AI",
            })
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[DataLake] Không lưu được lượt quét hóa đơn: {e}")

    @classmethod
    def ingest_invoice_confirmation(cls, user_id: int, draft: Dict[str, Any], final: Dict[str, Any],
                                    transaction_id: Optional[int]) -> None:
        """Phiếu người dùng đã duyệt và ghi sổ: nhãn đúng để đối chiếu với bản máy đọc."""
        scan_id = (draft or {}).get("scan_id")
        if not scan_id:
            return
        try:
            keys = ("intent", "items", "total_amount", "merchant", "date", "supplier_id", "payment_status", "amount_paid")
            cls._write_json(("feedback", "invoice"), scan_id, {
                "scan_id": scan_id, "user_id": user_id, "transaction_id": transaction_id,
                "draft_items": draft.get("items"), "final": {k: final.get(k) for k in keys if k in final},
                "created_at": datetime.now().isoformat(), "data_classification": "USER_FEEDBACK",
            })
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[DataLake] Không lưu được phiếu hóa đơn đã duyệt: {e}")

    # Nhãn admin duyệt + lịch sử xuất: lưu ở data_lake/ (cùng định dạng v1.2)
    _registry_lock = threading.Lock()
    VALID_TRAINING_STATUSES = {"PENDING", "READY", "EXPORTED", "TRAINED", "SKIPPED"}
    _export_history_lock = threading.Lock()
    MAX_EXPORT_HISTORY = 500

    @classmethod
    def get_training_registry_path(cls) -> str:
        cls.init_storage()
        return os.path.join(cls.get_base_dir(), "training_registry.json")

    @staticmethod
    def approved_voice_ids(registry: dict) -> set:
        """
        Mẫu Admin ĐÃ DUYỆT NHÃN = đủ điều kiện vào tầng Dataset (Gold): có nhãn Admin (ngày gán nhãn / nhãn transcript,
        intent, entities) hoặc trạng thái huấn luyện READY / EXPORTED / TRAINED, và không bị đánh dấu SKIPPED.
        Người dùng bấm xác nhận KHÔNG đủ để vào Gold. Một nguồn duy nhất cho danh sách, thẻ thống kê và Tổng quan.
        """
        ids = set()
        for vid, entry in (registry or {}).items():
            if not str(vid).isdigit() or not isinstance(entry, dict):
                continue
            st = str(entry.get("training_status") or "PENDING").upper()
            if st == "SKIPPED":
                continue
            if (
                entry.get("labeled_at")
                or entry.get("labeled_transcript")
                or entry.get("labeled_intent")
                or entry.get("labeled_entities") is not None
                or st in ("READY", "EXPORTED", "TRAINED")
            ):
                ids.add(int(vid))
        return ids

    @classmethod
    def load_training_registry(cls) -> Dict[str, Dict[str, Any]]:
        path = cls.get_training_registry_path()
        with cls._registry_lock:
            if not os.path.exists(path):
                return {}
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                records = data.get("records") if isinstance(data, dict) else {}
                return records if isinstance(records, dict) else {}
            except Exception as e:
                logger.warning(f"Không thể đọc training_registry.json: {e}")
                return {}

    @classmethod
    def _save_training_registry_unlocked(cls, records: Dict[str, Dict[str, Any]]) -> None:
        path = cls.get_training_registry_path()
        tmp_path = f"{path}.tmp"
        payload = {
            "updated_at": datetime.now().isoformat(),
            "records": records,
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    @classmethod
    def get_training_meta(cls, voice_id: int, registry: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
        reg = registry if registry is not None else cls.load_training_registry()
        entry = reg.get(str(voice_id)) or {}
        return {
            "training_status": entry.get("training_status") or "PENDING",
            "trained_version": entry.get("trained_version"),
            "exported_batch": entry.get("exported_batch"),
            "labeled_transcript": entry.get("labeled_transcript"),
            "labeled_intent": entry.get("labeled_intent"),
            "labeled_entities": entry.get("labeled_entities"),
            "labeled_region": entry.get("labeled_region"),
            "label_note": entry.get("label_note"),
            "labeled_at": entry.get("labeled_at"),
            "exported_at": entry.get("exported_at"),
            "trained_at": entry.get("trained_at"),
            "audio_deleted_at": entry.get("audio_deleted_at"),
        }

    @classmethod
    def update_training_label(
        cls,
        voice_id: int,
        labeled_transcript: Optional[str] = None,
        labeled_intent: Optional[str] = None,
        labeled_entities: Optional[Dict[str, Any]] = None,
        labeled_region: Optional[str] = None,
        training_status: Optional[str] = None,
        trained_version: Optional[str] = None,
        label_note: Optional[str] = None,
    ) -> Dict[str, Any]:
        path = cls.get_training_registry_path()
        now_iso = datetime.now().isoformat()
        with cls._registry_lock:
            records: Dict[str, Dict[str, Any]] = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and isinstance(data.get("records"), dict):
                        records = data["records"]
                except Exception:
                    records = {}

            key = str(voice_id)
            entry = dict(records.get(key) or {})

            if labeled_transcript is not None:
                entry["labeled_transcript"] = labeled_transcript.strip()
            if labeled_intent is not None:
                entry["labeled_intent"] = labeled_intent.strip() or None
            if labeled_entities is not None:
                entry["labeled_entities"] = labeled_entities
            if labeled_region is not None:
                entry["labeled_region"] = labeled_region.strip() or None
            if label_note is not None:
                entry["label_note"] = label_note.strip() or None

            if training_status is not None:
                norm_status = training_status.strip().upper()
                if norm_status in cls.VALID_TRAINING_STATUSES:
                    entry["training_status"] = norm_status
                    if norm_status == "TRAINED":
                        entry["trained_at"] = now_iso
                        if trained_version:
                            entry["trained_version"] = trained_version.strip()
                    elif norm_status == "EXPORTED" and trained_version:
                        entry["exported_batch"] = trained_version.strip()
                        entry["exported_at"] = now_iso
            elif not entry.get("training_status") or entry.get("training_status") == "PENDING":
                entry["training_status"] = "READY"

            if trained_version is not None and trained_version.strip():
                if entry.get("training_status") == "TRAINED":
                    entry["trained_version"] = trained_version.strip()
                elif entry.get("training_status") == "EXPORTED":
                    entry["exported_batch"] = trained_version.strip()

            entry["labeled_at"] = now_iso
            records[key] = entry
            cls._save_training_registry_unlocked(records)
            return cls.get_training_meta(voice_id, registry=records)

    @classmethod
    def bulk_update_training_status(
        cls,
        voice_ids: List[int],
        training_status: str,
        batch_or_version: Optional[str] = None,
    ) -> int:
        norm_status = training_status.strip().upper()
        if norm_status not in cls.VALID_TRAINING_STATUSES:
            return 0

        path = cls.get_training_registry_path()
        now_iso = datetime.now().isoformat()
        with cls._registry_lock:
            records: Dict[str, Dict[str, Any]] = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and isinstance(data.get("records"), dict):
                        records = data["records"]
                except Exception:
                    records = {}

            updated = 0
            for vid in voice_ids:
                key = str(vid)
                entry = dict(records.get(key) or {})
                entry["training_status"] = norm_status
                if norm_status == "EXPORTED":
                    entry["exported_at"] = now_iso
                    if batch_or_version:
                        entry["exported_batch"] = batch_or_version.strip()
                elif norm_status == "TRAINED":
                    entry["trained_at"] = now_iso
                    if batch_or_version:
                        entry["trained_version"] = batch_or_version.strip()
                elif batch_or_version:
                    entry["trained_version"] = batch_or_version.strip()
                records[key] = entry
                updated += 1

            cls._save_training_registry_unlocked(records)
            return updated

    @classmethod
    def mark_audio_deleted(cls, voice_ids: List[int]) -> int:
        if not voice_ids:
            return 0
        path = cls.get_training_registry_path()
        now_iso = datetime.now().isoformat()
        with cls._registry_lock:
            records: Dict[str, Dict[str, Any]] = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and isinstance(data.get("records"), dict):
                        records = data["records"]
                except Exception:
                    records = {}

            for vid in voice_ids:
                key = str(vid)
                entry = dict(records.get(key) or {})
                entry["audio_deleted_at"] = now_iso
                records[key] = entry

            cls._save_training_registry_unlocked(records)
            return len(voice_ids)

    @classmethod
    def remove_training_entries(cls, voice_ids: List[int]) -> int:
        if not voice_ids:
            return 0
        path = cls.get_training_registry_path()
        with cls._registry_lock:
            records: Dict[str, Dict[str, Any]] = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and isinstance(data.get("records"), dict):
                        records = data["records"]
                except Exception:
                    records = {}

            removed = 0
            for vid in voice_ids:
                if records.pop(str(vid), None) is not None:
                    removed += 1
            if removed > 0:
                cls._save_training_registry_unlocked(records)
            return removed

    @classmethod
    def delete_record_files(cls, voice_id: int, created_at: Optional[datetime] = None) -> int:
        """Xóa toàn bộ file snapshot của voice_id trong 4 zone Data Lake."""
        meta = cls.get_storage_meta(voice_id, created_at)
        base = cls.get_base_dir()
        removed = 0
        for key in ("raw_path", "processed_path", "feedback_path", "dataset_path"):
            rel = meta.get(key)
            if not rel:
                continue
            abs_path = os.path.join(base, rel.replace("/", os.sep))
            if os.path.isfile(abs_path):
                try:
                    os.remove(abs_path)
                    removed += 1
                except Exception as e:
                    logger.warning(f"Không thể xóa file Data Lake {abs_path}: {e}")
        return removed

    # =========================================================================
    # EXPORT HISTORY (JSON ledger trong data_lake/export_history.json)
    # Lưu lịch sử các lần xuất CSV / ZIP kèm Voice / Training JSONL
    # =========================================================================
    _export_history_lock = threading.Lock()
    MAX_EXPORT_HISTORY = 500

    @classmethod
    def get_export_history_path(cls) -> str:
        cls.init_storage()
        return os.path.join(cls.get_base_dir(), "export_history.json")

    @classmethod
    def _load_export_history_unlocked(cls) -> List[Dict[str, Any]]:
        path = cls.get_export_history_path()
        if not os.path.exists(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("items") if isinstance(data, dict) else []
            return items if isinstance(items, list) else []
        except Exception as e:
            logger.warning(f"Không thể đọc export_history.json: {e}")
            return []

    @classmethod
    def _save_export_history_unlocked(cls, items: List[Dict[str, Any]]) -> None:
        path = cls.get_export_history_path()
        tmp_path = f"{path}.tmp"
        payload = {
            "updated_at": datetime.now().isoformat(),
            "items": items[: cls.MAX_EXPORT_HISTORY],
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    @classmethod
    def append_export_history(cls, entry: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now()
        record = {
            "id": entry.get("id") or f"EXP-{int(now.timestamp() * 1000)}",
            "export_type": entry.get("export_type") or "CSV",
            "filename": entry.get("filename"),
            "from_date": entry.get("from_date"),
            "to_date": entry.get("to_date"),
            "status_filter": entry.get("status_filter"),
            "intent_filter": entry.get("intent_filter"),
            "include_audio": bool(entry.get("include_audio", False)),
            "record_count": int(entry.get("record_count") or 0),
            "audio_count": int(entry.get("audio_count") or 0),
            "voice_ids": list(entry.get("voice_ids") or []),
            "audio_deleted": bool(entry.get("audio_deleted", False)),
            "audio_deleted_at": entry.get("audio_deleted_at"),
            "audio_deleted_count": int(entry.get("audio_deleted_count") or 0),
            "exported_by_id": entry.get("exported_by_id"),
            "exported_by_name": entry.get("exported_by_name"),
            "created_at": entry.get("created_at") or now.isoformat(),
        }
        with cls._export_history_lock:
            items = cls._load_export_history_unlocked()
            items.insert(0, record)
            cls._save_export_history_unlocked(items)
        return record

    @classmethod
    def list_export_history(cls, limit: int = 50) -> Tuple[List[Dict[str, Any]], int]:
        with cls._export_history_lock:
            items = cls._load_export_history_unlocked()
            total = len(items)
            return items[:limit], total

    @classmethod
    def mark_export_history_audio_deleted(
        cls,
        export_id: str,
        deleted_count: int,
    ) -> Optional[Dict[str, Any]]:
        if not export_id:
            return None
        now_iso = datetime.now().isoformat()
        with cls._export_history_lock:
            items = cls._load_export_history_unlocked()
            updated_item = None
            for it in items:
                if isinstance(it, dict) and it.get("id") == export_id:
                    it["audio_deleted"] = True
                    it["audio_deleted_at"] = now_iso
                    it["audio_deleted_count"] = int(deleted_count)
                    updated_item = it
                    break
            if updated_item is not None:
                cls._save_export_history_unlocked(items)
            return updated_item

    @classmethod
    def _read_json(cls, zone: str, scan_id: str, day: str) -> Dict[str, Any]:
        try:
            with open(os.path.join(cls.get_base_dir(), zone, "invoice", day, f"{scan_id}.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @classmethod
    def list_invoice_scans(cls, page: int = 1, limit: int = 20) -> Dict[str, Any]:
        """Các lượt quét hóa đơn, mới nhất trước: bản máy đọc và (nếu đã ghi sổ) bản người dùng duyệt."""
        root = Path(cls.get_base_dir())
        files = sorted(root.glob("processed/invoice/*/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        # Phiếu duyệt có thể nằm ở thư mục ngày khác ngày quét (quét đêm, ghi sáng hôm sau)
        confirmed = {p.stem: p.parent.name for p in root.glob("feedback/invoice/*/*.json")}
        items = []
        for path in files[(page - 1) * limit: page * limit]:
            scan_id, day = path.stem, path.parent.name
            scan = cls._read_json("processed", scan_id, day)
            done = cls._read_json("feedback", scan_id, confirmed[scan_id]) if scan_id in confirmed else {}
            items.append({
                "scan_id": scan_id, "user_id": scan.get("user_id"), "created_at": scan.get("created_at"),
                "status": scan.get("status"), "review_reasons": scan.get("review_reasons") or [],
                "ocr_text": (scan.get("ocr") or {}).get("text"), "confidence": (scan.get("ocr") or {}).get("confidence"),
                "receipt": scan.get("receipt"), "confirmed": done.get("final"),
                "transaction_id": done.get("transaction_id"),
            })
        return {"items": items, "page": page, "limit": limit, "total": len(files)}

    @classmethod
    def invoice_image_path(cls, scan_id: str) -> Optional[Path]:
        return next(Path(cls.get_base_dir()).glob(f"raw/invoice/*/{scan_id}.jpg"), None)

    @classmethod
    def _extract_llm_dict(cls, llm_output: Any) -> Dict[str, Any]:
        if isinstance(llm_output, dict):
            return llm_output
        if isinstance(llm_output, str):
            try:
                return json.loads(llm_output)
            except Exception:
                return {}
        return {}

    @classmethod
    def ingest_record(
        cls,
        record: VoiceRecord,
        user: Optional[User] = None,
        transaction: Optional[Transaction] = None,
        db: Optional[Session] = None
    ) -> Dict[str, Any]:
        """
        Ingest một VoiceRecord vào Data Lake.
        Hoàn toàn độc lập (decoupled), không làm ảnh hưởng hay rollback giao dịch MySQL.
        """
        if not record or not record.voice_id:
            return {
                "success": False,
                "error": "Bản ghi VoiceRecord không hợp lệ: thiếu voice_id",
                "storage_paths": {}
            }

        try:
            from app.middlewares.system_log_middleware import get_current_request_id
            resolved_req_id = get_current_request_id()

            cls.init_storage()
            base = cls.get_base_dir()

            c_date = record.created_at or datetime.now()
            day_folder = c_date.strftime("%Y-%m-%d")
            voice_id = record.voice_id

            llm_data = cls._extract_llm_dict(record.llm_output)
            ai_meta = llm_data.get("_ai_metadata") if isinstance(llm_data.get("_ai_metadata"), dict) else {}
            provider = llm_data.get("provider") or ai_meta.get("llm", {}).get("provider") or ("Groq" if record.processing_time is not None else None)
            model = llm_data.get("model") or ai_meta.get("llm", {}).get("model") or ("whisper-large-v3-turbo" if record.audio_path else None)
            prompt_ver = llm_data.get("prompt_version") or ai_meta.get("prompt_version")
            pipe_ver = llm_data.get("pipeline_version") or ai_meta.get("pipeline_version")
            # Token LLM input / output của giao dịch (cộng dồn mọi lần gọi LLM cho bản ghi này)
            from app.ai.token_usage import summary as token_summary
            token_usage = token_summary(llm_data)

            storage_paths: Dict[str, str] = {}

            # 1. ZONE RAW: Lưu vết tham chiếu âm thanh và thông tin gốc
            raw_dir = os.path.join(base, "raw", "voice", day_folder)
            os.makedirs(raw_dir, exist_ok=True)
            raw_file = os.path.join(raw_dir, f"{voice_id}.json")

            raw_payload = {
                "voice_record_id": voice_id,
                "user_id": record.user_id or (user.user_id if user else None),
                "audio_path": record.audio_path,
                "request_id": resolved_req_id,
                "created_at": c_date.isoformat(),
                "data_classification": "RAW_SOURCE"
            }
            with open(raw_file, "w", encoding="utf-8") as f:
                json.dump(raw_payload, f, ensure_ascii=False, indent=2)
            storage_paths["raw"] = os.path.relpath(raw_file, base).replace("\\", "/")

            # 2. ZONE PROCESSED: Lưu snapshot kết quả xử lý AI
            proc_dir = os.path.join(base, "processed", "ai_result", day_folder)
            os.makedirs(proc_dir, exist_ok=True)
            proc_file = os.path.join(proc_dir, f"{voice_id}.json")

            proc_payload = {
                "voice_record_id": voice_id,
                "transcript": record.transcript,
                "intent": record.intent or llm_data.get("intent"),
                "entities": llm_data.get("entities") or {},
                "confidence": float(record.confidence) if record.confidence is not None else None,
                "processing_time": record.processing_time,
                "provider": provider,
                "model": model,
                "prompt_version": prompt_ver,
                "pipeline_version": pipe_ver,
                "token_usage": token_usage,
                "input_tokens": token_usage["input_tokens"] if token_usage else None,
                "output_tokens": token_usage["output_tokens"] if token_usage else None,
                "total_tokens": token_usage["total_tokens"] if token_usage else None,
                "status": record.status,
                "error_message": record.error_message,
                "request_id": resolved_req_id,
                "created_at": c_date.isoformat(),
                "data_classification": "PROCESSED_AI"
            }
            with open(proc_file, "w", encoding="utf-8") as f:
                json.dump(proc_payload, f, ensure_ascii=False, indent=2)
            storage_paths["processed"] = os.path.relpath(proc_file, base).replace("\\", "/")

            # 3. ZONE FEEDBACK: Lưu hiệu chỉnh của người dùng (nếu có)
            from app.services.admin_voice_ai_service import AdminVoiceAiService
            correction = None
            if db:
                correction = AdminVoiceAiService._detect_user_correction(llm_data, transaction, db, voice_id=voice_id)

            if correction:
                fb_dir = os.path.join(base, "feedback", "correction", day_folder)
                os.makedirs(fb_dir, exist_ok=True)
                fb_file = os.path.join(fb_dir, f"{voice_id}.json")
                fb_payload = {
                    "voice_record_id": voice_id,
                    "transaction_id": record.transaction_id,
                    "correction": correction,
                    "request_id": resolved_req_id,
                    "created_at": c_date.isoformat(),
                    "data_classification": "USER_FEEDBACK"
                }
                with open(fb_file, "w", encoding="utf-8") as f:
                    json.dump(fb_payload, f, ensure_ascii=False, indent=2)
                storage_paths["feedback"] = os.path.relpath(fb_file, base).replace("\\", "/")

            # 4. ZONE DATASET: Mẫu dữ liệu hoàn chỉnh phục vụ nghiên cứu & AI evaluation
            # Chỉ ghi nhận vào Zone DATASET khi người dùng đã xác nhận đồng ý giao dịch (status == "SUCCESS")
            if record.status == "SUCCESS":
                ds_dir = os.path.join(base, "dataset", day_folder)
                os.makedirs(ds_dir, exist_ok=True)
                ds_file = os.path.join(ds_dir, f"{voice_id}.json")

                dataset_payload = {
                    "dataset_id": f"DS-{voice_id}",
                    "voice_record_id": voice_id,
                    "transaction_id": record.transaction_id,
                    "audio_source": record.audio_path,
                    "transcript": record.transcript,
                    "intent": record.intent or llm_data.get("intent"),
                    "entities": llm_data.get("entities") or {},
                    "confidence": float(record.confidence) if record.confidence is not None else None,
                    "provider": provider,
                    "model": model,
                    "prompt_version": prompt_ver,
                    "pipeline_version": pipe_ver,
                    "token_usage": token_usage,
                    "input_tokens": token_usage["input_tokens"] if token_usage else None,
                    "output_tokens": token_usage["output_tokens"] if token_usage else None,
                    "user_correction": correction,
                    "status": "SUCCESS",
                    "request_id": resolved_req_id,
                    "created_at": c_date.isoformat(),
                    "ingested_at": datetime.now().isoformat(),
                    "data_classification": "RESEARCH_DATASET"
                }
                with open(ds_file, "w", encoding="utf-8") as f:
                    json.dump(dataset_payload, f, ensure_ascii=False, indent=2)
                storage_paths["dataset"] = os.path.relpath(ds_file, base).replace("\\", "/")
            else:
                # Nếu không phải SUCCESS (bị hủy hoặc chưa xác nhận), xóa file dataset nếu từng tồn tại
                ds_file = os.path.join(base, "dataset", day_folder, f"{voice_id}.json")
                if os.path.exists(ds_file):
                    try:
                        os.remove(ds_file)
                    except Exception:
                        pass

            logger.info(f"Data Lake ingested voice_record_id={voice_id} successfully (status={record.status})")
            return {
                "success": True,
                "voice_record_id": voice_id,
                "storage_paths": storage_paths
            }

        except Exception as e:
            logger.error(f"Lỗi khi ingest vào Data Lake cho record {record.voice_id}: {e}", exc_info=True)
            return {
                "success": False,
                "voice_record_id": record.voice_id,
                "error": str(e),
                "storage_paths": {}
            }

    @classmethod
    def get_storage_meta(cls, voice_id: int, created_at: Optional[datetime]) -> Dict[str, Any]:
        """Tính toán metadata đường dẫn trong Data Lake cho bản ghi."""
        base = cls.get_base_dir()
        c_date = created_at or datetime.now()
        day_folder = c_date.strftime("%Y-%m-%d")
        month_folder = c_date.strftime("%Y-%m")

        def resolve_path(zone_sub: str, fid: Any):
            day_rel = f"{zone_sub}/{day_folder}/{fid}.json"
            day_abs = os.path.join(base, zone_sub, day_folder, f"{fid}.json")
            if os.path.exists(day_abs):
                return day_rel, day_abs
            month_rel = f"{zone_sub}/{month_folder}/{fid}.json"
            month_abs = os.path.join(base, zone_sub, month_folder, f"{fid}.json")
            if os.path.exists(month_abs):
                return month_rel, month_abs
            return day_rel, day_abs

        raw_rel, raw_abs = resolve_path(os.path.join("raw", "voice"), voice_id)
        proc_rel, proc_abs = resolve_path(os.path.join("processed", "ai_result"), voice_id)
        fb_rel, fb_abs = resolve_path(os.path.join("feedback", "correction"), voice_id)
        ds_rel, ds_abs = resolve_path("dataset", voice_id)

        return {
            "storage_type": "LOCAL_FS",
            "raw_path": raw_rel.replace("\\", "/") if os.path.exists(raw_abs) else None,
            "processed_path": proc_rel.replace("\\", "/") if os.path.exists(proc_abs) else None,
            "feedback_path": fb_rel.replace("\\", "/") if os.path.exists(fb_abs) else None,
            "dataset_path": ds_rel.replace("\\", "/") if os.path.exists(ds_abs) else None,
            "ingested_at": c_date
        }

    @classmethod
    def save_correction_feedback(
        cls,
        voice_record_id: Optional[int],
        ai_result: Dict[str, Any],
        final_transaction: Dict[str, Any],
        diff: Dict[str, Any],
        correction_type: str = "MANUAL_EDIT",
        transaction_id: Optional[int] = None,
        user_id: Optional[int] = None,
        created_at: Optional[datetime] = None
    ) -> Optional[str]:
        """
        Ghi nhận bản hiệu chỉnh của người dùng vào Zone Feedback/Correction trong Data Lake.
        Bảo toàn bản AI hiểu ban đầu (ai_result) và bản người dùng đã sửa (final_transaction),
        kèm phần khác biệt (diff) và kiểu sửa đổi (correction_type).
        """
        try:
            cls.init_storage()
            base = cls.get_base_dir()
            c_date = created_at or datetime.now()
            day_folder = c_date.strftime("%Y-%m-%d")

            fb_dir = os.path.join(base, "feedback", "correction", day_folder)
            os.makedirs(fb_dir, exist_ok=True)

            identifier = voice_record_id or (f"tx_{transaction_id}" if transaction_id else f"corr_{int(c_date.timestamp())}")
            fb_file = os.path.join(fb_dir, f"{identifier}.json")

            from app.middlewares.system_log_middleware import get_current_request_id
            resolved_req_id = get_current_request_id()

            correction_payload = {
                "voice_record_id": voice_record_id,
                "transaction_id": transaction_id,
                "user_id": user_id,
                "ai_result": ai_result,
                "final_transaction": final_transaction,
                "correction": {
                    "ai": diff.get("ai", {}),
                    "correction": diff.get("correction", {})
                },
                "diff": diff,
                "correction_type": correction_type,
                "request_id": resolved_req_id,
                "created_at": c_date.isoformat(),
                "data_classification": "USER_FEEDBACK"
            }

            with open(fb_file, "w", encoding="utf-8") as f:
                json.dump(correction_payload, f, ensure_ascii=False, indent=2)

            rel_path = os.path.relpath(fb_file, base).replace("\\", "/")
            logger.info(f"Saved correction feedback to Data Lake: {rel_path}")
            return rel_path
        except Exception as e:
            logger.warning(f"Không thể ghi nhận correction feedback vào Data Lake: {e}")
            return None
