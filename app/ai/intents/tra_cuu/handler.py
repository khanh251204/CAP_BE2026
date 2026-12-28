import asyncio
from typing import Any

from app.ai.intents.kiem_kho.handler import KiemKhoHandler
from app.ai.intents.missing_info import _is_empty
from app.ai.intents.tim_san_pham.handler import TimSanPhamHandler
from app.ai.mcp.client import call_mcp_tool, normalize_mcp_result
from app.services.permission_service import PermissionService
from app.services.stock_status import _fmt
from .payload import build_payload
from .validator import LOAI, validate

# App bản hiện tại hiển thị câu trả lời theo tên intent cũ (thẻ báo cáo / tồn kho / danh sách sản phẩm).
# Trả thêm `display_intent` để app dùng lại các thẻ đó; loại khác giữ intent = tra_cuu.
_REPORT_LOAI = ("loi_lo", "doanh_thu", "chi_phi", "nhap_hang")


class TraCuuHandler:
    """
    Business workflow cho intent: tra_cuu (READ-ONLY, không cần xác nhận)
    - LLM chỉ cho biết người dùng hỏi GÌ (loai), khi nào (thoi_gian), về ai / món nào.
    - Kiểm tra quyền xem theo loai, sau đó gọi MCP lấy số liệu. Mọi con số do backend tính.
    """

    def __init__(self):
        self._stock = KiemKhoHandler()
        self._search = TimSanPhamHandler()

    async def handle(
        self,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        intent: str = "tra_cuu"
    ) -> dict:
        val_result = validate(entities)
        if not val_result["success"]:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": val_result["missing_fields"],
                "message": val_result["message"]
            }

        payload = build_payload(entities=entities, text=text)
        loai = payload["loai"]
        # Hỏi nợ đích danh một nhà cung cấp cũng là xem nợ nhà cung cấp
        code = "supplier:read" if loai == "no_mot_nguoi" and not _is_empty(payload.get("supplier")) else LOAI[loai]
        if not await asyncio.to_thread(PermissionService.has_permission, user_id, code):
            return {
                "success": False,
                "status": "forbidden",
                "intent": intent,
                "loai": loai,
                "message": "Tài khoản của bạn chưa có quyền xem thông tin này.",
            }

        if loai == "tim_hang":
            return await self._search_product(user_id, payload, text, intent)
        if loai == "ton_kho" and not _is_empty(payload["product"]):
            # Chỉ hỏi tồn: không truyền quantity để không bao giờ thành phiếu kiểm kê
            result = await self._stock.handle(user_id, {"product": payload["product"]}, text, intent)
            return self._tag(result, intent, loai, "kiem_kho")

        result = normalize_mcp_result(await call_mcp_tool("lookup", {"payload": payload, "user_id": user_id}))
        if loai in _REPORT_LOAI:
            return self._tag(result, intent, loai, "bao_cao")
        return self._tag(result, intent, loai, "tim_san_pham" if loai == "ton_kho" else None)

    async def _search_product(self, user_id: int, payload: dict, text: str, intent: str) -> dict:
        result = await self._search.handle(user_id, {"product": payload["product"]}, text, intent)
        products = result.get("products") or [] if isinstance(result, dict) else []
        if len(products) == 1:
            p = products[0]
            unit = p.get("default_unit") or ""
            name = p.get("product_name") or p.get("name")
            price = float(p.get("unit_price") or 0)
            price_text = f"giá {_fmt(price)}đ" + (f"/{unit}" if unit else "") if price > 0 else "chưa đặt giá bán"
            result["message"] = f"Có bán '{name}', {price_text}."
        return self._tag(result, intent, "tim_hang", "tim_san_pham")

    @staticmethod
    def _tag(result: Any, intent: str, loai: str, display_intent: str | None) -> dict:
        if not isinstance(result, dict) or "success" not in result:
            return {
                "success": False, "status": "error", "intent": intent, "loai": loai,
                "message": "Có lỗi xảy ra khi tra cứu số liệu.",
            }
        tagged = {**result, "intent": intent, "loai": loai}
        if result.get("success") and display_intent:
            tagged["display_intent"] = display_intent
        return tagged
