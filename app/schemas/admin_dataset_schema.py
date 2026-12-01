from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field


class AdminDatasetPagination(BaseModel):
    page: int = Field(..., description="Trang hiện tại (1-based)")
    limit: int = Field(..., description="Số bản ghi trên mỗi trang")
    total: int = Field(..., description="Tổng số bản ghi thỏa điều kiện")
    total_pages: int = Field(..., description="Tổng số trang")


class AdminDatasetItem(BaseModel):
    id: int = Field(..., description="ID bản ghi Data Lake / VoiceRecord")
    voice_record_id: int = Field(..., description="ID Voice Record gốc")
    data_type: str = Field(..., description="Phân loại dữ liệu: RAW, PROCESSED, FEEDBACK, DATASET")
    source_type: str = Field(..., description="Nguồn dữ liệu: VOICE_PIPELINE, MOBILE, WEB")
    user_id: Optional[int] = Field(None, description="ID người dùng")
    user_name: Optional[str] = Field(None, description="Họ tên người dùng")
    user_phone: Optional[str] = Field(None, description="Số điện thoại liên hệ")
    user_email: Optional[str] = Field(None, description="Email liên hệ")
    store_name: Optional[str] = Field(None, description="Tên cửa hàng")
    region: Optional[str] = Field(None, description="Khu vực / Tỉnh thành của người dùng (VD: Huế, Tỉnh Ninh Bình...)")
    region_group: Optional[str] = Field(None, description="Nhóm khu vực: HUE (Huế) | OTHER (Tỉnh khác)")
    labeled_region: Optional[str] = Field(None, description="Khu vực do Admin gán nhãn (nếu có)")
    transcript: Optional[str] = Field(None, description="Chuỗi văn bản STT nhận dạng")
    intent: Optional[str] = Field(None, description="Mã intent phân loại")
    confidence: Optional[float] = Field(None, description="Độ tin cậy STT")
    status: str = Field(..., description="Trạng thái xử lý: SUCCESS, FAILED, PROCESSING, REVIEW")
    has_correction: bool = Field(False, description="Có dữ liệu hiệu chỉnh từ người dùng không")
    audio_url: Optional[str] = Field(None, description="URL stream/nghe file âm thanh")
    storage_path: Optional[str] = Field(None, description="Đường dẫn snapshot lưu trữ trong Data Lake")
    model: Optional[str] = Field(None, description="Tên mô hình AI đã xử lý bản ghi")
    input_tokens: Optional[int] = Field(None, description="Tổng số input tokens gửi lên LLM")
    output_tokens: Optional[int] = Field(None, description="Tổng số output tokens LLM trả về")
    total_tokens: Optional[int] = Field(None, description="Tổng số tokens (input + output)")
    llm_calls: Optional[int] = Field(None, description="Số lần gọi LLM")
    training_status: str = Field("PENDING", description="Trạng thái huấn luyện: PENDING, READY, EXPORTED, TRAINED, SKIPPED")
    trained_version: Optional[str] = Field(None, description="Phiên bản model đã train mẫu này (VD: v3)")
    exported_batch: Optional[str] = Field(None, description="Tên mẻ đã xuất đi train (VD: v3)")
    labeled_transcript: Optional[str] = Field(None, description="Transcript đã được Admin nghe và sửa chuẩn")
    labeled_intent: Optional[str] = Field(None, description="Intent đã được Admin gán nhãn chuẩn")
    audio_deleted_at: Optional[str] = Field(None, description="Thời điểm đã xóa audio trên Cloudinary")
    created_at: Optional[datetime] = Field(None, description="Thời điểm khởi tạo bản ghi")


class AdminDatasetListResponse(BaseModel):
    items: List[AdminDatasetItem] = Field(..., description="Danh sách bản ghi dataset trong Data Lake")
    pagination: AdminDatasetPagination = Field(..., description="Thông tin phân trang")


class AdminDatasetStorageMeta(BaseModel):
    storage_type: str = Field("LOCAL_FS", description="Loại lưu trữ Data Lake: LOCAL_FS hoặc OBJECT_STORAGE")
    raw_path: Optional[str] = Field(None, description="Đường dẫn lưu trữ Zone Raw")
    processed_path: Optional[str] = Field(None, description="Đường dẫn lưu trữ Zone Processed")
    feedback_path: Optional[str] = Field(None, description="Đường dẫn lưu trữ Zone Feedback / Correction")
    dataset_path: Optional[str] = Field(None, description="Đường dẫn lưu trữ Zone Dataset")
    ingested_at: Optional[datetime] = Field(None, description="Thời điểm ingest vào Data Lake")


class AdminDatasetDetailResponse(BaseModel):
    id: int = Field(..., description="ID bản ghi dataset")
    voice_record_id: int = Field(..., description="ID Voice Record liên kết")
    data_type: str = Field(..., description="Phân loại: RAW, PROCESSED, FEEDBACK, DATASET")
    source_type: str = Field(..., description="Nguồn dữ liệu: VOICE_PIPELINE")
    status: str = Field("PROCESSING", description="Trạng thái: SUCCESS, FAILED, PROCESSING, REVIEW")
    user_id: Optional[int] = Field(None, description="ID người dùng")
    user_name: Optional[str] = Field(None, description="Họ tên người dùng")
    user_phone: Optional[str] = Field(None, description="Số điện thoại liên hệ")
    user_email: Optional[str] = Field(None, description="Email liên hệ")
    store_name: Optional[str] = Field(None, description="Tên cửa hàng")
    region: Optional[str] = Field(None, description="Khu vực / Tỉnh thành của người dùng")
    region_group: Optional[str] = Field(None, description="Nhóm khu vực: HUE (Huế) | OTHER (Tỉnh khác)")
    labeled_region: Optional[str] = Field(None, description="Khu vực do Admin gán nhãn (nếu có)")
    audio_url: Optional[str] = Field(None, description="URL stream/nghe file âm thanh bảo mật")
    transcript: Optional[str] = Field(None, description="Văn bản nhận dạng giọng nói")
    intent: Optional[str] = Field(None, description="Intent AI phân loại")
    entities: Dict[str, Any] = Field(default_factory=dict, description="Các thực thể trích xuất động")
    confidence: Dict[str, Optional[float]] = Field(default_factory=dict, description="Các chỉ số độ tin cậy thực tế")
    validation: Dict[str, Any] = Field(default_factory=dict, description="Kết quả kiểm tra nghiệp vụ backend")
    correction: Optional[Dict[str, Any]] = Field(None, description="Hiệu chỉnh từ người dùng (nếu có)")
    transaction: Optional[Dict[str, Any]] = Field(None, description="Giao dịch phát sinh (nếu có)")
    processing: Dict[str, Any] = Field(default_factory=dict, description="Thông tin metadata tiến trình xử lý kỹ thuật")
    storage: AdminDatasetStorageMeta = Field(..., description="Thông tin metadata lưu trữ trong Data Lake")
    training_status: str = Field("PENDING", description="Trạng thái huấn luyện: PENDING, READY, EXPORTED, TRAINED, SKIPPED")
    trained_version: Optional[str] = Field(None, description="Phiên bản model đã train mẫu này")
    exported_batch: Optional[str] = Field(None, description="Tên mẻ đã xuất đi train")
    labeled_transcript: Optional[str] = Field(None, description="Transcript đã được Admin sửa chuẩn")
    labeled_intent: Optional[str] = Field(None, description="Intent đã được Admin gán nhãn chuẩn")
    labeled_entities: Optional[Dict[str, Any]] = Field(None, description="Entities đã được Admin gán nhãn chuẩn")
    label_note: Optional[str] = Field(None, description="Ghi chú gán nhãn của Admin")
    labeled_at: Optional[str] = Field(None, description="Thời điểm gán nhãn gần nhất")
    exported_at: Optional[str] = Field(None, description="Thời điểm xuất đi train gần nhất")
    trained_at: Optional[str] = Field(None, description="Thời điểm xác nhận đã train")
    audio_deleted_at: Optional[str] = Field(None, description="Thời điểm xóa audio trên Cloudinary")
    created_at: Optional[datetime] = Field(None, description="Thời điểm khởi tạo")


class AdminDatasetSummaryResponse(BaseModel):
    total_records: int = Field(..., description="Tổng số bản ghi trong Data Lake")
    raw_count: int = Field(..., description="Số bản ghi có dữ liệu thô (Audio/Source)")
    processed_count: int = Field(..., description="Số bản ghi đã qua xử lý AI (Transcript/Intent/Entities)")
    correction_count: int = Field(..., description="Số bản ghi có hiệu chỉnh người dùng (Human-in-the-loop)")
    dataset_count: int = Field(..., description="Số mẫu hợp lệ sẵn sàng cho AI Dataset / Evaluation")
    intents_breakdown: Dict[str, int] = Field(default_factory=dict, description="Phân bổ số lượng mẫu theo từng intent")
    status_breakdown: Dict[str, int] = Field(default_factory=dict, description="Phân bổ số lượng theo trạng thái")
    training_breakdown: Dict[str, int] = Field(default_factory=dict, description="Phân bổ theo trạng thái train (PENDING, READY, EXPORTED, TRAINED, SKIPPED)")
    region_breakdown: Dict[str, int] = Field(default_factory=dict, description="Phân bổ số lượng mẫu theo khu vực / tỉnh thành")
    hue_count: int = Field(0, description="Số mẫu thuộc khu vực Huế")
    other_region_count: int = Field(0, description="Số mẫu thuộc các tỉnh / thành khác")


class AdminDatasetIngestResponse(BaseModel):
    success: bool = Field(..., description="Kết quả ingestion vào Data Lake")
    voice_record_id: int = Field(..., description="ID bản ghi được ingest")
    storage_paths: Dict[str, str] = Field(default_factory=dict, description="Đường dẫn các snapshot lưu trữ tại các zone")
    message: str = Field(..., description="Thông điệp kết quả")


class AdminDatasetLabelRequest(BaseModel):
    labeled_transcript: Optional[str] = Field(None, description="Transcript chuẩn sau khi Admin nghe lại")
    labeled_intent: Optional[str] = Field(None, description="Intent chuẩn sau khi Admin gán nhãn")
    labeled_entities: Optional[Dict[str, Any]] = Field(None, description="Entities chuẩn (JSON object)")
    labeled_region: Optional[str] = Field(None, description="Khu vực / tỉnh thành chuẩn (VD: Huế, Tỉnh Ninh Bình...)")
    training_status: Optional[str] = Field(
        None,
        description="Trạng thái huấn luyện: PENDING, READY, EXPORTED, TRAINED, SKIPPED",
    )
    trained_version: Optional[str] = Field(None, description="Phiên bản model (VD: v3)")
    label_note: Optional[str] = Field(None, description="Ghi chú thêm của Admin")


class AdminDatasetExportTrainingRequest(BaseModel):
    batch_name: str = Field(..., min_length=1, max_length=64, description="Tên mẻ xuất đi train (VD: v3)")
    include_statuses: List[str] = Field(
        default_factory=lambda: ["READY"],
        description="Các trạng thái training_status cần xuất (mặc định READY; có thể thêm PENDING)",
    )
    include_unlabeled_success: bool = Field(
        default=True,
        description="Có tự động gom thêm các mẫu SUCCESS/FEEDBACK chưa train (PENDING) không",
    )
    mark_as_exported: bool = Field(
        default=True,
        description="Đánh dấu các mẫu vừa xuất thành EXPORTED (batch_name)",
    )
    limit: int = Field(default=1000, ge=1, le=5000, description="Số lượng mẫu tối đa")


class AdminDatasetExportTrainingResponse(BaseModel):
    batch_name: str
    count: int
    voice_ids: List[int]
    jsonl: str
    items: List[Dict[str, Any]]


class AdminDatasetMarkTrainedRequest(BaseModel):
    trained_version: str = Field(..., min_length=1, max_length=64, description="Tên phiên bản model đã train (VD: v3)")
    exported_batch: Optional[str] = Field(None, description="Chốt tất cả mẫu đang ở trạng thái EXPORTED của mẻ này")
    voice_ids: Optional[List[int]] = Field(None, description="Hoặc danh sách voice_id cụ thể cần chốt đã train")
    delete_cloudinary_audio: bool = Field(
        default=False,
        description="Tự động xóa audio trên Cloudinary cho các mẫu vừa chốt đã train để tiết kiệm chi phí",
    )


class AdminDatasetMarkTrainedResponse(BaseModel):
    success: bool
    trained_version: str
    updated_count: int
    voice_ids: List[int]
    audio_cleanup: Optional[Dict[str, Any]] = None
    message: str


class AdminDatasetCleanupAudioRequest(BaseModel):
    include_skipped: bool = Field(default=True, description="Có xóa luôn audio của các mẫu SKIPPED không")
    voice_ids: Optional[List[int]] = Field(None, description="Giới hạn theo danh sách voice_id cụ thể (nếu truyền)")
    versions: Optional[List[str]] = Field(None, description="Chỉ xóa các mẫu thuộc danh sách phiên bản đã chọn (VD: ['v1', 'v2'])")
    export_history_id: Optional[str] = Field(None, description="ID bản ghi lịch sử xuất để đánh dấu đã xóa voice")


class AdminDatasetCleanupAudioResponse(BaseModel):
    success: bool
    processed: int
    deleted: int
    skipped: int
    failed: int
    voice_ids: List[int]
    message: str


class AdminDatasetExportBundleRequest(BaseModel):
    from_date: Optional[datetime] = Field(None, description="Thời gian bắt đầu lọc bản ghi")
    to_date: Optional[datetime] = Field(None, description="Thời gian kết thúc lọc bản ghi")
    intent: Optional[str] = Field(None, description="Lọc theo intent cụ thể")
    region: Optional[str] = Field(None, description="Lọc theo khu vực: HUE (Huế), OTHER (Tỉnh khác), hoặc tên tỉnh/thành")
    status: Optional[str] = Field("ALL", description="Trạng thái mẫu: ALL, SUCCESS, PROCESSING, FAILED...")
    include_audio: bool = Field(True, description="Có tải kèm file voice (audio) vào gói ZIP không")
    limit: int = Field(default=2000, ge=1, le=5000, description="Số lượng mẫu tối đa")


class AdminDatasetExportHistoryItem(BaseModel):
    id: str
    export_type: str
    filename: Optional[str] = None
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    status_filter: Optional[str] = None
    intent_filter: Optional[str] = None
    include_audio: bool = False
    record_count: int = 0
    audio_count: int = 0
    voice_ids: List[int] = Field(default_factory=list)
    audio_deleted: bool = False
    audio_deleted_at: Optional[str] = None
    audio_deleted_count: int = 0
    exported_by_id: Optional[int] = None
    exported_by_name: Optional[str] = None
    created_at: str


class AdminDatasetExportHistoryResponse(BaseModel):
    items: List[AdminDatasetExportHistoryItem]
    total: int


class AdminDatasetExportPreviewResponse(BaseModel):
    total_records: int
    audio_records: int
    cloudinary_audio_records: int


class AdminDatasetBulkVersionRequest(BaseModel):
    version: str = Field(..., min_length=1, max_length=64, description="Phiên bản / mẻ cần gán (VD: v1, v2, v3)")
    training_status: str = Field(
        default="TRAINED",
        description="Trạng thái huấn luyện muốn gán: PENDING, READY, EXPORTED, TRAINED, SKIPPED",
    )
    voice_ids: Optional[List[int]] = Field(None, description="Danh sách voice_id được tích chọn trong bảng")
    from_date: Optional[datetime] = Field(None, description="Phân loại theo khoảng ngày: từ ngày")
    to_date: Optional[datetime] = Field(None, description="Phân loại theo khoảng ngày: đến ngày")
    status: Optional[str] = Field("ALL", description="Lọc trạng thái khi phân loại theo khoảng ngày")
    intent: Optional[str] = Field(None, description="Lọc intent khi phân loại theo khoảng ngày")


class AdminDatasetBulkVersionResponse(BaseModel):
    success: bool
    version: str
    training_status: str
    updated_count: int
    voice_ids: List[int]
    message: str
