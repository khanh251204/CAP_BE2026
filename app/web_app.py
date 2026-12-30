"""
Phục vụ bản web của app mobile ngay trên BE: đặt WEB_DIST_DIR thì "/" là trang web, cùng địa chỉ
với API (/api/v2) nên không vướng CORS và giữ được cookie đăng nhập.
"""
import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.websockets import WebSocketClose

logger = logging.getLogger(__name__)


class WebAppFiles(StaticFiles):
    """File tĩnh của bản web. Đường dẫn không có file (vd. tải lại trang) trả index.html."""

    async def __call__(self, scope, receive, send):
        # Mount "/" hứng cả những gì không khớp route nào: websocket thì đóng, /api/... thì 404 JSON
        if scope["type"] != "http":
            await WebSocketClose()(scope, receive, send)
            return
        path = (scope.get("path") or "").lstrip("/")
        if path == "api" or path.startswith("api/"):
            await JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not Found"})(
                scope, receive, send
            )
            return
        await super().__call__(scope, receive, send)

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            response = await super().get_response("index.html", scope)
        # Trang gốc luôn hỏi lại server, để build bản mới là người dùng nhận được ngay
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def mount_web(app: FastAPI, dist_dir: Optional[str]) -> None:
    """Gọi sau khi đã thêm mọi route, vì mount "/" khớp với tất cả đường dẫn."""
    folder = Path(dist_dir) if dist_dir else None
    if folder and (folder / "index.html").is_file():
        app.mount("/", WebAppFiles(directory=folder, html=True), name="web")
        logger.info("[Web] Phục vụ bản web tại / từ %s", folder)
        return
    if folder:
        logger.warning("[Web] WEB_DIST_DIR=%s không có index.html, bỏ qua", folder)

    @app.get("/")
    def root():
        return {"message": "Expense Tracker Backend is Running!"}
