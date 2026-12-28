from datetime import datetime
from typing import Any

from app.ai.intents.tra_cuu.thoi_gian import resolve_thoi_gian
from app.ai.intents.tra_cuu.validator import resolve_loai
from app.services.period_service import PeriodService


def build_payload(entities: dict[str, Any], text: str = "") -> dict:
    """Mapping dữ liệu entities của tra_cuu thành payload chuẩn cho MCP lookup."""
    loai = resolve_loai(entities)
    today = datetime.now(PeriodService.get_tz(None)).date()
    # "Món nào bán chạy nhất" không nói thời gian: một ngày quá ít để xếp hạng nên lấy tháng này
    period_params, period_label = resolve_thoi_gian(
        entities.get("thoi_gian") or entities.get("date"),
        text,
        today,
        default="thang_nay" if loai == "ban_chay" else "hom_nay",
    )
    return {
        "loai": loai,
        "period_params": period_params,
        "period_label": period_label,
        "customer": entities.get("customer"),
        "supplier": entities.get("supplier"),
        "product": entities.get("product"),
        "input_text": text,
    }
