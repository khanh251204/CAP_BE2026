import inspect
from functools import lru_cache
from typing import Any

from app.ai.intents.mua_hang.handler import MuaHangHandler
from app.ai.intents.ban_hang.handler import BanHangHandler
from app.ai.intents.khach_ghi_no.handler import KhachGhiNoHandler
from app.ai.intents.thu_no_khach.handler import ThuNoKhachHandler
from app.ai.intents.ghi_no_nha_cung_cap.handler import GhiNoNhaCungCapHandler
from app.ai.intents.tra_no_nha_cung_cap.handler import TraNoNhaCungCapHandler
from app.ai.intents.chi_phi.handler import ChiPhiHandler

_mua_hang = MuaHangHandler()
_ban_hang = BanHangHandler()
_khach_ghi_no = KhachGhiNoHandler()
_thu_no_khach = ThuNoKhachHandler()
_ghi_no_ncc = GhiNoNhaCungCapHandler()
_tra_no_ncc = TraNoNhaCungCapHandler()
_chi_phi = ChiPhiHandler()

# Phạm vi AI v1.1: Chỉ định tuyến 7 intent cốt lõi (Capstone 1) và các alias tương đương
HANDLERS = {
    "ban_hang": _ban_hang,
    "mua_hang": _mua_hang,
    "nhap_hang": _mua_hang,  # cùng một nghiệp vụ với mua_hang
    "chi_phi": _chi_phi,
    "chi_tien": _chi_phi,
    "khach_ghi_no": _khach_ghi_no,
    "ghi_no_khach_hang": _khach_ghi_no,
    "thu_no_khach": _thu_no_khach,
    "thu_no_khach_hang": _thu_no_khach,
    "ghi_no_nha_cung_cap": _ghi_no_ncc,
    "ncc_ghi_no": _ghi_no_ncc,
    "ghi_no_ncc": _ghi_no_ncc,
    "tra_no_nha_cung_cap": _tra_no_ncc,
    "thu_no_nha_cung_cap": _tra_no_ncc,
    "tra_no_ncc": _tra_no_ncc,
}


@lru_cache(maxsize=32)
def _accepts_business_type(handle_fn: Any) -> bool:
    try:
        return "business_type" in inspect.signature(handle_fn).parameters
    except (TypeError, ValueError):
        return False


class IntentRouter:
    """
    Router chỉ chịu trách nhiệm định tuyến intent -> handler.
    Không chứa validation, payload building, MCP, hay database logic.
    """

    @staticmethod
    def get_handler(intent: str):
        return HANDLERS.get(intent)

    @staticmethod
    async def route(
        intent: str,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        business_type: str | None = None
    ) -> dict:
        handler = IntentRouter.get_handler(intent)
        if not handler:
            return {
                "success": False,
                "status": "error",
                "intent": intent,
                "message": f"Intent chưa được hỗ trợ: {intent}"
            }

        kwargs = {
            "user_id": user_id,
            "entities": entities,
            "text": text,
            "intent": intent
        }
        if _accepts_business_type(handler.handle):
            kwargs["business_type"] = business_type

        return await handler.handle(**kwargs)

