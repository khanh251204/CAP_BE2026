from datetime import datetime
import re
from typing import Any

from app.ai.intents.bao_cao.payload import _fold
from app.ai.intents.tra_cuu.thoi_gian import parse_period, resolve_thoi_gian
from app.ai.intents.tra_cuu.validator import resolve_loai
from app.services.period_service import PeriodService


# So trên câu đã bỏ dấu
_NOT_SOLD_OUT = re.compile(r"\b(?:chua|khong|chang)(?: (?:ban|dung|xai|sap|bi))* het\b")
_RUNNING_OUT = re.compile(r"\bhet\b|\b(?:sap|gan) can\b|\bcan (?:kho|kiet)\b|\bcon it\b|\bit hang\b")


def stock_view(text: str) -> str:
    """
    Hỏi tồn kho không nêu tên món: "món nào sắp hết" -> low; "còn món nào chưa bán hết", "kho còn những gì" -> in_stock.
    "chưa bán hết" có chữ "hết" nhưng là hỏi hàng còn, nên xét phủ định trước.
    """
    folded = " ".join(_fold(text).split())
    if _NOT_SOLD_OUT.search(folded):
        return "in_stock"
    return "low" if not folded or _RUNNING_OUT.search(folded) else "in_stock"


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
        # Câu có nói mốc thời gian: hỏi "ai nợ" thì trả người nợ mới trong kỳ, không chỉ số còn nợ
        "period_said": parse_period(text, today) is not None,
        "customer": entities.get("customer"),
        "supplier": entities.get("supplier"),
        "product": entities.get("product"),
        "input_text": text,
        "stock_view": stock_view(text),
    }
