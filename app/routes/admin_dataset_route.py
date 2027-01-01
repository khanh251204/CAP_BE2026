from datetime import datetime
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_permission, require_admin_area
from app.schemas.admin_dataset_schema import (
    AdminDatasetListResponse,
    AdminDatasetDetailResponse,
    AdminDatasetSummaryResponse,
    AdminDatasetIngestResponse,
    AdminDatasetLabelRequest,
    AdminDatasetExportTrainingRequest,
    AdminDatasetExportTrainingResponse,
    AdminDatasetMarkTrainedRequest,
    AdminDatasetMarkTrainedResponse,
    AdminDatasetCleanupAudioRequest,
    AdminDatasetCleanupAudioResponse,
    AdminDatasetExportBundleRequest,
    AdminDatasetExportHistoryResponse,
    AdminDatasetExportPreviewResponse,
    AdminDatasetBulkVersionRequest,
    AdminDatasetBulkVersionResponse,
)
from app.services.admin_dataset_service import AdminDatasetService
from app.models.user_model import User
from app.services.data_lake_service import DataLakeService
from app.services.dataset_export_job_service import DatasetExportJobService


class DatasetIngestRequest(BaseModel):
    voice_id: int = Field(..., ge=1, description="ID bản ghi giọng nói (Voice_Record) cần đưa vào dataset")

router = APIRouter(
    prefix="/admin/datasets",
    tags=["Admin - Data Lake & Dataset Management"],
    dependencies=[Depends(require_admin_area)],
)


@router.get(
    "",
    response_model=AdminDatasetListResponse,
    summary="Xem danh sách bộ dữ liệu Data Lake",
    description="Truy vấn danh sách các mẫu dữ liệu trong Data Lake (phân loại RAW, PROCESSED, FEEDBACK, DATASET) có phân trang và bộ lọc.",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def list_dataset(
    page: int = Query(1, ge=1, description="Trang hiện tại (1-based)"),
    limit: int = Query(20, ge=1, le=100, description="Số bản ghi trên trang"),
    search: Optional[str] = Query(None, description="Từ khóa tìm kiếm trong transcript"),
    data_type: Optional[str] = Query(None, description="Phân loại: RAW, PROCESSED, FEEDBACK, DATASET"),
    source_type: Optional[str] = Query(None, description="Nguồn: VOICE_PIPELINE"),
    intent: Optional[str] = Query(None, description="Lọc theo intent"),
    status: Optional[str] = Query(None, description="Lọc theo trạng thái: SUCCESS, FAILED..."),
    training_status: Optional[str] = Query(None, description="Lọc theo trạng thái train: PENDING, READY, EXPORTED, TRAINED, SKIPPED"),
    from_date: Optional[datetime] = Query(None, alias="from", description="Thời gian bắt đầu"),
    to_date: Optional[datetime] = Query(None, alias="to", description="Thời gian kết thúc"),
    db: Session = Depends(get_db),
):
    return AdminDatasetService.list_dataset(
        db=db,
        page=page,
        limit=limit,
        search=search,
        data_type=data_type,
        source_type=source_type,
        intent=intent,
        status_filter=status,
        training_status=training_status,
        from_date=from_date,
        to_date=to_date,
    )


@router.get(
    "/invoices",
    summary="Hóa đơn đã quét trong Data Lake",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def list_invoice_scans(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    data = DataLakeService.list_invoice_scans(page, limit)
    ids = {it["user_id"] for it in data["items"] if it["user_id"]}
    names = dict(db.query(User.user_id, User.full_name).filter(User.user_id.in_(ids)).all()) if ids else {}
    for it in data["items"]:
        it["user_name"] = names.get(it["user_id"])
    return data


@router.get(
    "/invoices/{scan_id}/image",
    summary="Ảnh hóa đơn đã quét",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def get_invoice_image(scan_id: str = Path(..., pattern=r"^[0-9a-f]{32}$")):
    image = DataLakeService.invoice_image_path(scan_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không còn ảnh của lượt quét này")
    return FileResponse(image, media_type="image/jpeg")


@router.get(
    "/summary",
    response_model=AdminDatasetSummaryResponse,
    summary="Xem thống kê tổng quan Data Lake",
    description="Báo cáo số lượng bản ghi theo từng zone trong Data Lake, phân bổ intent và trạng thái xử lý.",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def get_dataset_summary(db: Session = Depends(get_db)):
    return AdminDatasetService.get_summary(db=db)


@router.get(
    "/export",
    response_model=List[Dict[str, Any]],
    summary="Xuất dữ liệu Dataset phục vụ AI Evaluation / Research",
    description="Trích xuất các mẫu dữ liệu kèm nhãn intent, entities, model và tham chiếu audio theo khoảng ngày và trạng thái.",
    dependencies=[Depends(require_permission("admin_dataset:export"))],
)
def export_dataset(
    response: Response,
    intent: Optional[str] = Query(None, description="Lọc theo intent cụ thể"),
    status: Optional[str] = Query("ALL", description="Trạng thái mẫu (ALL, SUCCESS, PROCESSING, FAILED...)"),
    from_date: Optional[datetime] = Query(None, alias="from", description="Thời gian bắt đầu"),
    to_date: Optional[datetime] = Query(None, alias="to", description="Thời gian kết thúc"),
    limit: int = Query(2000, ge=1, le=5000, description="Số lượng mẫu tối đa"),
    record_history: bool = Query(False, description="Ghi nhận lượt xuất này vào lịch sử xuất"),
    current_admin_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    dataset, history_id = AdminDatasetService.export_dataset(
        db=db,
        intent=intent,
        status_filter=status,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        record_history=record_history,
        admin_user_id=current_admin_id,
    )
    if history_id:
        response.headers["X-Export-History-Id"] = history_id
    return dataset


@router.get(
    "/export-preview",
    response_model=AdminDatasetExportPreviewResponse,
    summary="Đếm nhanh tổng số bản ghi và file voice trong khoảng ngày sắp xuất",
    description="Trả về số lượng bản ghi và file voice thỏa điều kiện lọc trước khi bấm xuất.",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def preview_export_dataset(
    intent: Optional[str] = Query(None, description="Lọc theo intent cụ thể"),
    status: Optional[str] = Query("ALL", description="Trạng thái mẫu (ALL, SUCCESS, PROCESSING, FAILED...)"),
    from_date: Optional[datetime] = Query(None, alias="from", description="Thời gian bắt đầu"),
    to_date: Optional[datetime] = Query(None, alias="to", description="Thời gian kết thúc"),
    db: Session = Depends(get_db),
):
    return AdminDatasetService.preview_export_count(
        db=db,
        intent=intent,
        status_filter=status,
        from_date=from_date,
        to_date=to_date,
    )


@router.get(
    "/export-history",
    response_model=AdminDatasetExportHistoryResponse,
    summary="Xem lịch sử các lần xuất Dataset / Voice",
    description="Trả về danh sách các lần xuất CSV, gói ZIP kèm Voice và mẻ Training JSONL gần nhất.",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def list_export_history(
    limit: int = Query(50, ge=1, le=200, description="Số bản ghi lịch sử tối đa"),
):
    return AdminDatasetService.list_export_history(limit=limit)


@router.post(
    "/export-bundle",
    summary="Xuất Excel chia 4 tầng Data Lake (.xlsx) hoặc gói ZIP kèm thư mục voice",
    description="Nếu include_audio=False: trả về file Excel (.xlsx) chia 5 sheet (Tong_Hop, 1_RAW, 2_PROCESSED, 3_FEEDBACK, 4_DATASET). Nếu include_audio=True: đóng gói .zip gồm dataset.xlsx (đã gắn hyperlink audio_file), dataset.csv, dataset.json và thư mục audio/.",
    dependencies=[Depends(require_permission("admin_dataset:export"))],
)
def export_dataset_bundle(
    data: AdminDatasetExportBundleRequest,
    current_admin_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    ext = "zip" if data.include_audio else "xlsx"
    filename = f"voicecash_dataset_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
    file_bytes, record_count, audio_count, history_id = AdminDatasetService.export_bundle_zip(
        db=db,
        intent=data.intent,
        status_filter=data.status,
        from_date=data.from_date,
        to_date=data.to_date,
        include_audio=data.include_audio,
        limit=data.limit,
        admin_user_id=current_admin_id,
        filename=filename,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Exported-Count": str(record_count),
        "X-Audio-Count": str(audio_count),
    }
    if history_id:
        headers["X-Export-History-Id"] = history_id
    media_type = (
        "application/zip"
        if data.include_audio
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        content=file_bytes,
        media_type=media_type,
        headers=headers,
    )


@router.get(
    "/{id}",
    response_model=AdminDatasetDetailResponse,
    summary="Xem chi tiết một bản ghi Dataset trong Data Lake",
    description="Xem đầy đủ dữ liệu thô, kết quả AI, hiệu chỉnh của người dùng, liên kết giao dịch và vị trí lưu trữ trong Data Lake.",
    dependencies=[Depends(require_permission("admin_dataset:read"))],
)
def get_dataset_detail(id: int, db: Session = Depends(get_db)):
    return AdminDatasetService.get_dataset_detail(db=db, voice_id=id)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AdminDatasetIngestResponse,
    summary="Ingest bản ghi Voice Processing vào Data Lake",
    description="Kích hoạt quá trình snapshot lưu trữ bản ghi vào các vùng Raw, Processed, Feedback và Dataset trong Data Lake.",
    dependencies=[Depends(require_permission("admin_dataset:manage"))],
)
def ingest_voice_record_to_lake(data: DatasetIngestRequest, db: Session = Depends(get_db)):
    return AdminDatasetService.ingest_voice_record(db=db, voice_id=data.voice_id)


@router.patch(
    "/{id}/label",
    response_model=AdminDatasetDetailResponse,
    summary="Gán nhãn & cập nhật trạng thái train cho bản ghi Dataset",
    description="Cho phép Admin nghe lại voice, chỉnh sửa transcript/intent/entities chuẩn và cập nhật trạng thái train (PENDING, READY, EXPORTED, TRAINED, SKIPPED).",
    dependencies=[Depends(require_permission("admin_dataset:manage"))],
)
def update_dataset_label(
    id: int,
    data: AdminDatasetLabelRequest,
    db: Session = Depends(get_db),
):
    return AdminDatasetService.update_label(db=db, voice_id=id, payload=data)


@router.post(
    "/export-training",
    response_model=AdminDatasetExportTrainingResponse,
    summary="Xuất mẻ dữ liệu JSONL đi train và đánh dấu EXPORTED",
    description="Gom các mẫu READY (và tùy chọn mẫu SUCCESS/FEEDBACK chưa train), ưu tiên nhãn Admin > Feedback > AI, xuất JSONL và đánh dấu EXPORTED theo batch_name.",
    dependencies=[Depends(require_permission("admin_dataset:export"))],
)
def export_training_batch(
    data: AdminDatasetExportTrainingRequest,
    current_admin_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    return AdminDatasetService.export_training_batch(db=db, payload=data, admin_user_id=current_admin_id)


@router.post(
    "/mark-trained",
    response_model=AdminDatasetMarkTrainedResponse,
    summary="Chốt trạng thái ĐÃ TRAIN cho mẻ dữ liệu",
    description="Chuyển các mẫu đang ở trạng thái EXPORTED sang TRAINED (kèm tên phiên bản model) và tùy chọn tự động xóa audio trên Cloudinary.",
    dependencies=[Depends(require_permission("admin_dataset:manage"))],
)
def mark_batch_trained(
    data: AdminDatasetMarkTrainedRequest,
    db: Session = Depends(get_db),
):
    return AdminDatasetService.mark_batch_trained(db=db, payload=data)


@router.post(
    "/bulk-version",
    response_model=AdminDatasetBulkVersionResponse,
    summary="Phân loại phiên bản hàng loạt theo dòng đã chọn hoặc khoảng ngày",
    description="Gán phiên bản (v1, v2, v3...) và trạng thái train cho danh sách voice_ids đã tích chọn hoặc các bản ghi trong khoảng ngày.",
    dependencies=[Depends(require_permission("admin_dataset:manage"))],
)
def bulk_assign_dataset_version(
    data: AdminDatasetBulkVersionRequest,
    db: Session = Depends(get_db),
):
    return AdminDatasetService.bulk_assign_version(db=db, payload=data)


@router.post(
    "/cleanup-audio",
    response_model=AdminDatasetCleanupAudioResponse,
    summary="Dọn audio đã train trên Cloudinary để tiết kiệm chi phí",
    description="Xóa file audio trên Cloudinary cho các bản ghi đã TRAINED (và tùy chọn SKIPPED), đồng thời cập nhật audio_path = NULL.",
    dependencies=[Depends(require_permission("admin_dataset:manage"))],
)
def cleanup_trained_audio(
    data: AdminDatasetCleanupAudioRequest,
    db: Session = Depends(get_db),
):
    return AdminDatasetService.cleanup_trained_audio(db=db, payload=data)


# ---------- Xuất dataset chạy nền (không bị tunnel cắt khi xuất lâu) ----------
_export_perm = [Depends(require_permission("admin_dataset:export"))]


@router.post(
    "/export-jobs",
    summary="Tạo việc xuất dataset chạy nền",
    description="Trả ngay mã việc. Hỏi tiến độ ở GET /export-jobs/{id}, xong thì tải ở /export-jobs/{id}/download.",
    dependencies=_export_perm,
)
def create_export_job(
    data: AdminDatasetExportBundleRequest,
    current_admin_id: int = Depends(get_current_user_id),
):
    params = data.model_dump(mode="json")
    return DatasetExportJobService.start(params, current_admin_id)


@router.get("/export-jobs/{job_id}", summary="Tiến độ việc xuất nền", dependencies=_export_perm)
def get_export_job(job_id: str):
    return DatasetExportJobService.get(job_id)


@router.post("/export-jobs/{job_id}/cancel", summary="Huỷ việc xuất nền", dependencies=_export_perm)
def cancel_export_job(job_id: str):
    return DatasetExportJobService.cancel(job_id)


@router.get("/export-jobs/{job_id}/download", summary="Tải file của việc xuất đã xong", dependencies=_export_perm)
def download_export_job(job_id: str):
    job = DatasetExportJobService.file_for_download(job_id)
    media_type = (
        "application/zip"
        if job.get("include_audio")
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    headers = {
        "X-Exported-Count": str(job.get("record_count") or 0),
        "X-Audio-Count": str(job.get("audio_count") or 0),
    }
    if job.get("history_id"):
        headers["X-Export-History-Id"] = str(job["history_id"])
    return FileResponse(job["file_path"], media_type=media_type, filename=job["filename"], headers=headers)
