from typing import Any

MAX_MATERIALS = 30


def _text(value: Any) -> str:
    return str(value or "").strip()


def build_materials(entities: dict[str, Any]) -> list[dict]:
    """
    Danh sách nguyên liệu LLM trích xuất. Chuẩn là entities.materials; model nhỏ hay điền nhầm vào `items`
    hoặc dùng tên trường khác, nên nhận cả các dạng đó.
    """
    raw = entities.get("materials")
    if not isinstance(raw, list) or not raw:
        raw = entities.get("items")
    dish = _text(entities.get("product")).casefold()
    rows = []
    for it in raw if isinstance(raw, list) else []:
        if isinstance(it, str):
            it = {"product": it}
        if not isinstance(it, dict):
            continue
        name = _text(it.get("product") or it.get("material") or it.get("product_name") or it.get("name"))
        # Model lặp lại chính món đang khai trong danh sách nguyên liệu
        if not name or name.casefold() == dish:
            continue
        rows.append({"product": name, "quantity": it.get("quantity"), "unit": _text(it.get("unit")) or None})
    return rows[:MAX_MATERIALS]


def build_payload(entities: dict[str, Any], text: str = "") -> dict:
    return {
        "dish": _text(entities.get("product")),
        "materials": build_materials(entities),
        "batch": entities.get("quantity"),
    }
