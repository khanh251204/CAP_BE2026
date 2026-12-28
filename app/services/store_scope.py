"""
Ai đang thao tác, trên sổ của ai.

Dữ liệu cửa hàng gắn user_id của chủ. Nhân viên đăng nhập bằng tài khoản riêng nhưng get_current_user_id trả về
user_id của CHỦ, nên mọi nghiệp vụ sẵn có chạy đúng trên sổ của chủ. Những chỗ cần biết đúng người bấm
(kiểm quyền, phiên chờ xác nhận) hỏi ở đây.
"""
from contextvars import ContextVar
from typing import Optional, Tuple

# (người đăng nhập, chủ sổ), do get_current_user_id đặt cho từng request
_scope: ContextVar[Optional[Tuple[int, int]]] = ContextVar("store_scope", default=None)


def enter(actor_id: int, owner_id: int) -> None:
    _scope.set((actor_id, owner_id))


def actor_of(user_id: int) -> int:
    """user_id là chủ sổ của request này thì trả về người đang bấm; còn lại giữ nguyên."""
    scope = _scope.get()
    return scope[0] if scope and scope[1] == user_id else user_id


def current() -> Optional[Tuple[int, int]]:
    return _scope.get()
