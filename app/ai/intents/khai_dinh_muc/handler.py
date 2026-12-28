import asyncio
from typing import Any

from app.ai.mcp.client import call_mcp_tool, normalize_mcp_result
from app.services.permission_service import PermissionService
from .payload import build_payload
from .validator import validate


class KhaiDinhMucHandler:
    """
    Business workflow cho intent: khai_dinh_muc (khai nguyên liệu cho 1 món).
    Chỉ dựng bản nháp (status = "bom_draft"), KHÔNG ghi DB và không qua bước xác nhận chung:
    app mở màn khai định mức điền sẵn, người dùng sửa rồi lưu bằng PUT /products/{id}/bom.
    """

    async def handle(self, user_id: int, entities: dict[str, Any], text: str, intent: str = "khai_dinh_muc") -> dict:
        val_result = validate(entities)
        if not val_result["success"]:
            return {**val_result, "intent": intent}

        if not await asyncio.to_thread(PermissionService.has_permission, user_id, "product:update"):
            return {
                "success": False,
                "status": "forbidden",
                "intent": intent,
                "message": "Bạn chưa có quyền sửa sản phẩm nên không khai định mức được. Hãy nhờ chủ cửa hàng.",
            }

        result = normalize_mcp_result(await call_mcp_tool(
            "prepare_bom_draft",
            {"payload": build_payload(entities, text), "user_id": user_id},
        ))
        return {**result, "intent": intent} if isinstance(result, dict) else result
