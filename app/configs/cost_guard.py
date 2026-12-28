import json

from fastapi import Request, Response
from fastapi.routing import APIRoute

from app.configs.store_roles import COST_READ

COST_FIELDS = ("last_import_price",)


def _strip(value):
    if isinstance(value, dict):
        return {k: None if k in COST_FIELDS else _strip(v) for k, v in value.items()}
    return [_strip(v) for v in value] if isinstance(value, list) else value


class CostGuardRoute(APIRoute):
    """Bỏ giá nhập khỏi câu trả lời khi người hỏi là nhân viên chưa được xem giá vốn."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            from app.services.permission_service import PermissionService
            from app.services.store_scope import current

            response = await handler(request)
            body = getattr(response, "body", None)
            scope = current()
            if not body or not scope or scope[0] == scope[1] or not any(f.encode() in body for f in COST_FIELDS):
                return response
            if PermissionService.has_permission(scope[0], COST_READ):
                return response
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return Response(json.dumps(_strip(json.loads(body)), ensure_ascii=False), response.status_code, headers)

        return guarded
