"""
Middleware bảo mật cho Backend v1:

1. RateLimitMiddleware  — giới hạn tần suất gọi API theo IP (cửa sổ trượt, trong bộ nhớ):
     - auth  : POST /api/v1/auth/* (đăng nhập, đăng ký, OTP, quên mật khẩu, Google) — chống dò mật khẩu / spam OTP
     - password: PUT /api/v1/users/me/password — chống dò mật khẩu hiện tại (không khóa tài khoản)
     - ai    : /api/v1/speech/transcriptions, /api/v1/agent/messages — chống lạm dụng chi phí Groq
     - default: mọi API còn lại
   Cấu hình: RATE_LIMIT_ENABLED, RATE_LIMIT_AUTH, RATE_LIMIT_PASSWORD, RATE_LIMIT_AI, RATE_LIMIT_DEFAULT (dạng "số_request/số_giây").
   Lưu ý: bộ đếm nằm trong từng worker (uvicorn --workers N); Nginx có thêm limit_req ở tầng proxy.

2. SecurityHeadersMiddleware — thêm header bảo mật (nosniff, chống clickjacking, Referrer-Policy,
   Permissions-Policy, HSTS khi chạy HTTPS, CSP cho response JSON, Cache-Control: no-store cho /auth).

3. HTTPSRedirectMiddleware — FORCE_HTTPS=true thì chuyển http -> https (đọc X-Forwarded-Proto từ Nginx),
   bỏ qua /health để healthcheck nội bộ trong container vẫn chạy.
"""
import os
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional, Tuple

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

EXEMPT_PATHS = (
    "/health", "/ready", "/live", "/docs", "/openapi.json", "/redoc", "/static",
    "/api/v1/ws/", "/api/v1/reports/ws/", "/api/v1/admin/realtime/",
)
AI_PATHS = ("/api/v1/speech/transcriptions", "/api/v1/agent/messages")
AUTH_PREFIX = "/api/v1/auth/"
CHANGE_PASSWORD_PATH = "/api/v1/users/me/password"
AUTH_EXEMPT = ("/api/v1/auth/refresh", "/api/v1/auth/logout")


def _flag(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def parse_rule(value: Optional[str], default: Tuple[int, int]) -> Tuple[int, int]:
    """'10/60' -> (10 request, 60 giây). Sai định dạng thì dùng mặc định."""
    try:
        count, seconds = (value or "").split("/")
        count, seconds = int(count), int(seconds)
        if count > 0 and seconds > 0:
            return count, seconds
    except (ValueError, AttributeError):
        pass
    return default


def client_ip(request: Request) -> str:
    # Chạy sau Nginx: uvicorn --proxy-headers đã đặt request.client = IP thật từ X-Forwarded-For
    # (chỉ tin proxy trong --forwarded-allow-ips), nên KHÔNG tự đọc header để tránh bị giả mạo.
    return request.client.host if request.client else "unknown"


def bucket_for(request: Request) -> Optional[str]:
    path = request.url.path
    if request.method == "OPTIONS" or path.startswith(EXEMPT_PATHS) or path == "/":
        return None
    # File của bản web (WEB_DIST_DIR) không tính vào giới hạn; mọi API đều nằm dưới /api/
    if request.method in ("GET", "HEAD") and not path.startswith("/api/"):
        return None
    if path.startswith(AUTH_PREFIX) and request.method == "POST" and not path.startswith(AUTH_EXEMPT):
        return "auth"
    if path.rstrip("/") == CHANGE_PASSWORD_PATH and request.method == "PUT":
        return "password"
    if path.startswith(AI_PATHS):
        return "ai"
    return "default"


class SlidingWindowLimiter:
    def __init__(self):
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()
        self._last_cleanup = time.monotonic()

    def hit(self, key: str, limit: int, window: int, now: Optional[float] = None) -> Tuple[bool, int, int]:
        """Trả về (cho phép?, số request còn lại, số giây phải chờ nếu bị chặn)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                retry = max(1, int(q[0] + window - now) + 1)
                return False, 0, retry
            q.append(now)
            if now - self._last_cleanup > 300:
                self._cleanup(now, window_max=3600)
            return True, limit - len(q), 0

    def _cleanup(self, now: float, window_max: int) -> None:
        for k in [k for k, q in self._hits.items() if not q or q[-1] <= now - window_max]:
            del self._hits[k]
        self._last_cleanup = now


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, enabled: Optional[bool] = None, rules: Optional[Dict[str, Tuple[int, int]]] = None):
        super().__init__(app)
        self.enabled = _flag("RATE_LIMIT_ENABLED", True) if enabled is None else enabled
        self.rules = rules or {
            "auth": parse_rule(os.getenv("RATE_LIMIT_AUTH"), (10, 60)),
            "password": parse_rule(os.getenv("RATE_LIMIT_PASSWORD"), (5, 60)),
            "ai": parse_rule(os.getenv("RATE_LIMIT_AI"), (30, 60)),
            "default": parse_rule(os.getenv("RATE_LIMIT_DEFAULT"), (300, 60)),
        }
        self.limiter = SlidingWindowLimiter()

    async def dispatch(self, request: Request, call_next):
        if not self.enabled:
            return await call_next(request)
        bucket = bucket_for(request)
        if bucket is None:
            return await call_next(request)

        limit, window = self.rules.get(bucket) or self.rules["default"]
        # auth: đếm riêng từng endpoint (đăng nhập sai không làm chặn luôn gửi OTP)
        scope = request.url.path if bucket == "auth" else bucket
        allowed, remaining, retry = self.limiter.hit(f"{client_ip(request)}|{scope}", limit, window)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "code": "RATE_LIMITED",
                    "message": f"Bạn thao tác quá nhanh. Vui lòng thử lại sau {retry} giây.",
                    "detail": f"Bạn thao tác quá nhanh. Vui lòng thử lại sau {retry} giây.",
                },
                headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0"},
            )
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return (proto or request.url.scheme) == "https"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, hsts_max_age: Optional[int] = None):
        super().__init__(app)
        self.hsts_max_age = int(os.getenv("HSTS_MAX_AGE", "31536000")) if hsts_max_age is None else hsts_max_age

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        # API giữ chặt. Bản web (ngoài /api) phải gửi origin và cho popup trả kết quả về,
        # nếu không nút "Tiếp tục với Google" báo "The given origin is not allowed".
        is_api = request.url.path.startswith("/api/")
        h.setdefault("Referrer-Policy", "no-referrer" if is_api else "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin" if is_api else "same-origin-allow-popups")
        if "application/json" in h.get("content-type", ""):
            h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if request.url.path.startswith(AUTH_PREFIX) or request.url.path.startswith("/api/v1/users/me"):
            h["Cache-Control"] = "no-store"
            h.setdefault("Pragma", "no-cache")
        if self.hsts_max_age > 0 and _is_https(request):
            h.setdefault("Strict-Transport-Security", f"max-age={self.hsts_max_age}; includeSubDomains")
        if "server" in h:
            del h["server"]
        return response


class HTTPSRedirectMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not _is_https(request) and not request.url.path.startswith(("/health", "/ready", "/live")):
            url = request.url.replace(scheme="https")
            return RedirectResponse(str(url), status_code=308)
        return await call_next(request)
