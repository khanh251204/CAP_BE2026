from typing import Any, Optional

from app.ai.intents.missing_info import _is_empty

# loai -> quyền cần có để xem. Phải khớp bảng `loai` trong app/ai/prompts/tra_cuu.py
LOAI: dict[str, str] = {
    "loi_lo": "report:read",
    "doanh_thu": "report:read",
    "chi_phi": "report:read",
    "nhap_hang": "report:read",
    "ban_chay": "report:read",
    "thu_no": "debt:read",
    "xep_hang_no": "debt:read",
    "no_mot_nguoi": "debt:read",
    "no_ncc": "supplier:read",
    "ton_kho": "inventory:read",
    "goi_y_nhap": "inventory:read",
    "tim_hang": "product:read",
}

EXAMPLES = "\"hôm nay lời lỗ bao nhiêu\", \"ai nợ nhiều nhất\", \"chị Lan nợ bao nhiêu\", \"coca còn mấy lon\""


def resolve_loai(entities: dict[str, Any]) -> Optional[str]:
    """`loai` LLM trả sai / bỏ trống: suy từ tên đã trích được, không có gì để suy thì None (hỏi lại)."""
    loai = str(entities.get("loai") or "").strip().lower()
    has_customer = not _is_empty(entities.get("customer"))
    if loai in LOAI:
        # Nêu đích danh khách thì hỏi nợ của người đó, không phải bảng xếp hạng
        return "no_mot_nguoi" if loai == "xep_hang_no" and has_customer else loai
    if has_customer:
        return "no_mot_nguoi"
    if not _is_empty(entities.get("supplier")):
        return "no_ncc"
    if not _is_empty(entities.get("product")):
        return "tim_hang"
    return None


def validate(entities: dict[str, Any]) -> dict:
    """Validate dữ liệu đầu vào cho tra_cuu."""
    loai = resolve_loai(entities)
    if loai is None:
        return {
            "success": False,
            "missing_fields": ["loai"],
            "message": f"Bạn muốn xem số liệu gì? Ví dụ: {EXAMPLES}.",
        }
    if loai == "no_mot_nguoi" and _is_empty(entities.get("customer")) and _is_empty(entities.get("supplier")):
        return {
            "success": False,
            "missing_fields": ["customer"],
            "message": "Bạn muốn xem nợ của ai? Ví dụ: \"chị Lan nợ bao nhiêu\".",
        }
    if loai == "tim_hang" and _is_empty(entities.get("product")):
        return {
            "success": False,
            "missing_fields": ["product"],
            "message": "Bạn muốn tìm sản phẩm nào? Ví dụ: \"coca giá bao nhiêu\".",
        }
    return {"success": True, "missing_fields": []}
