"""Xuất dataset chạy nền.

Admin tạo việc xuất -> BE trả ngay mã việc, một luồng nền làm việc xuất và ghi file ra
data_lake/exports/. Admin hỏi tiến độ, bấm Huỷ được, xong thì tải file về.
Mọi yêu cầu đều ngắn nên không bị tunnel (Cloudflare/ngrok) cắt giữa chừng.

Trạng thái việc giữ trong RAM và ghi ra file JSON cạnh file xuất, để khi BE khởi động lại
vẫn tải được file đã xong; việc đang chạy dở lúc BE tắt bị đánh dấu lỗi.
Chỉ chạy một việc xuất mỗi lúc cho đỡ nặng server (BE chạy 1 worker).
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import HTTPException, status

from app.configs.database import SessionLocal
from app.services.admin_dataset_service import AdminDatasetService, ExportCancelled
from app.services.data_lake_service import DataLakeService

logger = logging.getLogger(__name__)

RUNNING_STATES = ("QUEUED", "RUNNING", "CANCELLING")
KEEP_SECONDS = 3 * 24 * 3600  # file xuất giữ 3 ngày rồi tự xoá

PHASE_LABELS = {
    "query": "Đang lọc bản ghi",
    "audio": "Đang tải file voice",
    "rows": "Đang dựng dữ liệu",
    "file": "Đang ghi file Excel/CSV",
}


class DatasetExportJobService:
    _lock = threading.Lock()
    _jobs: Dict[str, Dict[str, Any]] = {}
    _cancel: Dict[str, threading.Event] = {}
    _loaded = False

    # ---------- lưu trữ ----------
    @staticmethod
    def _dir() -> str:
        d = os.path.join(DataLakeService.get_base_dir(), "exports")
        os.makedirs(d, exist_ok=True)
        return d

    @classmethod
    def _meta_path(cls, job_id: str) -> str:
        return os.path.join(cls._dir(), f"{job_id}.json")

    @classmethod
    def _save(cls, job: Dict[str, Any]) -> None:
        tmp = cls._meta_path(job["id"]) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(job, f, ensure_ascii=False)
        os.replace(tmp, cls._meta_path(job["id"]))

    @classmethod
    def _load_all(cls) -> None:
        """Nạp các việc cũ từ đĩa (gọi một lần). Việc còn đang chạy => BE đã tắt giữa chừng."""
        if cls._loaded:
            return
        cls._loaded = True
        for name in os.listdir(cls._dir()):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(cls._dir(), name), encoding="utf-8") as f:
                    job = json.load(f)
            except Exception:
                continue
            if job.get("status") in RUNNING_STATES:
                job["status"] = "FAILED"
                job["error"] = "BE khởi động lại khi đang xuất, vui lòng xuất lại."
                job["finished_at"] = datetime.now().isoformat()
                cls._remove_file(job)
                cls._save(job)
            cls._jobs[job["id"]] = job

    @classmethod
    def _remove_file(cls, job: Dict[str, Any]) -> None:
        path = job.get("file_path")
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                logger.warning("[ExportJob] Không xoá được %s", path)

    @classmethod
    def _cleanup_old(cls) -> None:
        now = time.time()
        for job_id, job in list(cls._jobs.items()):
            if job.get("status") in RUNNING_STATES:
                continue
            if now - job.get("created_ts", now) < KEEP_SECONDS:
                continue
            cls._remove_file(job)
            try:
                os.remove(cls._meta_path(job_id))
            except OSError:
                pass
            cls._jobs.pop(job_id, None)

    # ---------- dữ liệu trả về ----------
    @staticmethod
    def public(job: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in job.items() if k not in ("file_path", "params", "voice_ids", "admin_id")}
        total = job.get("total") or 0
        out["percent"] = 100 if job.get("status") == "DONE" else (
            min(99, int(job.get("done", 0) * 100 / total)) if total else 0
        )
        out["phase_label"] = PHASE_LABELS.get(job.get("phase") or "", "")
        if job.get("status") == "DONE":
            out["voice_ids"] = job.get("voice_ids") or []
        return out

    @classmethod
    def _get(cls, job_id: str) -> Dict[str, Any]:
        cls._load_all()
        job = cls._jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy việc xuất")
        return job

    # ---------- API ----------
    @classmethod
    def start(cls, params: Dict[str, Any], admin_id: Optional[int]) -> Dict[str, Any]:
        with cls._lock:
            cls._load_all()
            cls._cleanup_old()
            running = [j for j in cls._jobs.values() if j.get("status") in RUNNING_STATES]
            if running:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Đang có một lần xuất khác chạy, vui lòng chờ xong hoặc huỷ lần đó.",
                )
            job_id = uuid.uuid4().hex[:12]
            ext = "zip" if params.get("include_audio") else "xlsx"
            filename = f"voicecash_dataset_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
            job = {
                "id": job_id,
                "status": "QUEUED",
                "phase": "query",
                "done": 0,
                "total": 0,
                "filename": filename,
                "file_path": os.path.join(cls._dir(), f"{job_id}.{ext}"),
                "include_audio": bool(params.get("include_audio")),
                "params": params,
                "admin_id": admin_id,
                "created_at": datetime.now().isoformat(),
                "created_ts": time.time(),
                "finished_at": None,
                "record_count": None,
                "audio_count": None,
                "history_id": None,
                "size_bytes": None,
                "error": None,
            }
            cls._jobs[job_id] = job
            cls._cancel[job_id] = threading.Event()
            cls._save(job)

        threading.Thread(target=cls._run, args=(job_id,), name=f"dataset-export-{job_id}", daemon=True).start()
        return cls.public(job)

    @classmethod
    def get(cls, job_id: str) -> Dict[str, Any]:
        return cls.public(cls._get(job_id))

    @classmethod
    def cancel(cls, job_id: str) -> Dict[str, Any]:
        with cls._lock:
            job = cls._get(job_id)
            if job.get("status") in ("QUEUED", "RUNNING"):
                ev = cls._cancel.get(job_id)
                if ev:
                    ev.set()
                job["status"] = "CANCELLING"
                cls._save(job)
            return cls.public(job)

    @classmethod
    def file_for_download(cls, job_id: str) -> Dict[str, Any]:
        job = cls._get(job_id)
        path = job.get("file_path")
        if job.get("status") != "DONE" or not path or not os.path.isfile(path):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="File chưa sẵn sàng hoặc đã bị xoá, vui lòng xuất lại.",
            )
        return job

    # ---------- luồng nền ----------
    @classmethod
    def _run(cls, job_id: str) -> None:
        job = cls._jobs[job_id]
        ev = cls._cancel[job_id]
        last_save = [0.0]

        def on_progress(phase: str, done: int, total: int) -> None:
            job["phase"], job["done"], job["total"] = phase, done, total
            now = time.time()
            if now - last_save[0] > 2:  # ghi đĩa thưa thôi, RAM luôn mới nhất
                last_save[0] = now
                cls._save(job)

        if ev.is_set():
            cls._finish(job, "CANCELLED")
            return
        job["status"] = "RUNNING"
        cls._save(job)
        p = job["params"]
        db = SessionLocal()
        try:
            result = AdminDatasetService.export_bundle_to_file(
                db=db,
                out_path=job["file_path"],
                intent=p.get("intent"),
                region=p.get("region"),
                status_filter=p.get("status") or "ALL",
                from_date=datetime.fromisoformat(p["from_date"]) if p.get("from_date") else None,
                to_date=datetime.fromisoformat(p["to_date"]) if p.get("to_date") else None,
                include_audio=bool(p.get("include_audio")),
                limit=int(p.get("limit") or 2000),
                admin_user_id=job.get("admin_id"),
                filename=job["filename"],
                on_progress=on_progress,
                is_cancelled=ev.is_set,
            )
            if ev.is_set():
                cls._finish(job, "CANCELLED")
                return
            job.update(
                record_count=result["record_count"],
                audio_count=result["audio_count"],
                history_id=result["history_id"],
                voice_ids=result["voice_ids"],
                size_bytes=os.path.getsize(job["file_path"]) if os.path.isfile(job["file_path"]) else 0,
            )
            cls._finish(job, "DONE")
        except ExportCancelled:
            cls._finish(job, "CANCELLED")
        except HTTPException as exc:
            cls._finish(job, "FAILED", str(exc.detail))
        except Exception as exc:
            logger.exception("[ExportJob] %s lỗi", job_id)
            cls._finish(job, "FAILED", f"Lỗi khi xuất: {exc}")
        finally:
            db.close()
            cls._cancel.pop(job_id, None)

    @classmethod
    def _finish(cls, job: Dict[str, Any], state: str, error: Optional[str] = None) -> None:
        if state != "DONE":
            cls._remove_file(job)
        job["status"] = state
        job["error"] = error
        job["finished_at"] = datetime.now().isoformat()
        cls._save(job)
        logger.info("[ExportJob] %s -> %s", job["id"], state)
