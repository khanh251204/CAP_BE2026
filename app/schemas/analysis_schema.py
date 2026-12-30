from pydantic import BaseModel, Field, field_validator
from typing import Dict, Optional, List


class AnalysisRequest(BaseModel):
    text: str = Field(..., description="Văn bản hoặc câu nói giao dịch cần phân tích")
    session_id: Optional[str] = Field(None, description="ID phiên làm việc nếu có")
    voice_id: Optional[int] = Field(None, description="ID bản ghi Voice_Record từ bước STT")
    input_method: Optional[str] = Field(None, description="Phương thức nhập: VOICE hoặc MANUAL")
    audio_ids: Optional[List[str]] = Field(
        None, description="Mã âm thanh (audio_id) các đoạn nói trực tiếp của câu này, đúng thứ tự"
    )
    client_timing: Optional[Dict[str, float]] = Field(
        None,
        description="Thời gian đo ở app (ms): start_ms, ws_connect_ms, mic_ms, stop_to_text_ms, stt_roundtrip_ms...",
    )

    @field_validator("client_timing", mode="before")
    @classmethod
    def _clean_client_timing(cls, value):
        """Chỉ giữ số hợp lệ, tối đa 12 khóa, giới hạn 0..10 phút để số đo bất thường không làm hỏng thống kê."""
        if not isinstance(value, dict):
            return None
        out = {}
        for key, val in list(value.items())[:12]:
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue
            if num != num or num < 0 or num > 600_000:
                continue
            out[str(key)[:40]] = round(num, 1)
        return out or None


class FormDraftItem(BaseModel):
    """Một mặt hàng trong biểu mẫu nhập nhanh nhiều sản phẩm."""

    product: Optional[str] = Field(None, max_length=200, description="Tên sản phẩm")
    product_id: Optional[int] = Field(None, description="ID sản phẩm đã chọn từ danh sách")
    quantity: Optional[float] = Field(None, description="Số lượng")
    unit: Optional[str] = Field(None, max_length=50, description="Đơn vị")
    price: Optional[float] = Field(None, description="Đơn giá")
    total_price: Optional[float] = Field(None, description="Thành tiền nếu nhập tổng thay vì đơn giá")


class FormDraftRequest(BaseModel):
    """Nhập bằng biểu mẫu: app gửi sẵn nghiệp vụ + trường đã chọn (không qua LLM)."""

    intent: str = Field(..., description="ban_hang, mua_hang, chi_phi, khach_ghi_no, thu_no_khach, ghi_no_nha_cung_cap, tra_no_nha_cung_cap")
    product: Optional[str] = Field(None, max_length=200, description="Tên sản phẩm")
    product_id: Optional[int] = Field(None, description="ID sản phẩm đã chọn từ danh sách")
    quantity: Optional[float] = Field(None, description="Số lượng")
    unit: Optional[str] = Field(None, max_length=50, description="Đơn vị")
    price: Optional[float] = Field(None, description="Đơn giá, hoặc số tiền với chi phí / thu - trả nợ")
    total_price: Optional[float] = Field(None, description="Tổng tiền nếu người dùng nhập tổng thay vì đơn giá")
    items: Optional[List[FormDraftItem]] = Field(None, description="Danh sách nhiều sản phẩm (bán hàng / nhập hàng)")
    customer: Optional[str] = Field(None, max_length=200)
    customer_id: Optional[int] = None
    supplier: Optional[str] = Field(None, max_length=200)
    supplier_id: Optional[int] = None
    category: Optional[str] = Field(None, max_length=200, description="Khoản chi (chi_phi)")
    payment: Optional[str] = Field(None, description="cash | transfer | card | debt")
    note: Optional[str] = Field(None, max_length=300)
    date: Optional[str] = Field(None, description="YYYY-MM-DD, mặc định hôm nay")
    voice_id: Optional[int] = Field(None, description="ID bản ghi Voice_Record nếu biểu mẫu được mở để sửa lệnh giọng nói")
