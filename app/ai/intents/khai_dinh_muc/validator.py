from typing import Any

from app.ai.intents.missing_info import missing_message
from .payload import build_materials

EXAMPLE = "một ly cà phê sữa gồm 20 g cà phê và 30 ml sữa đặc"


def validate(entities: dict[str, Any]) -> dict:
    """Khai định mức (khai_dinh_muc): cần tên món và ít nhất một nguyên liệu. Thiếu lượng thì điền ở màn khai định mức."""
    missing = []
    if not str(entities.get("product") or "").strip():
        missing.append("product")
    if not build_materials(entities):
        missing.append("materials")
    if missing:
        return {
            "success": False,
            "status": "need_information",
            "missing_fields": missing,
            "message": missing_message(missing, EXAMPLE, {"product": "tên món", "materials": "nguyên liệu"}),
        }
    return {"success": True, "missing_fields": []}
