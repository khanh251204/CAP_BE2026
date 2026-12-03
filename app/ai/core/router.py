import inspect
from typing import Any, Optional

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

# Đúng 7 Intent chuẩn của Capstone 1 (v1)
CANONICAL_V1_INTENTS = (
    "ban_hang",
    "mua_hang",
    "chi_phi",
    "khach_ghi_no",
    "thu_no_khach",
    "ghi_no_nha_cung_cap",
    "tra_no_nha_cung_cap",
)

# Ánh xạ 7 intent cốt lõi và các alias tiếng Việt tương đương sang Handler
HANDLERS = {
    "ban_hang": _ban_hang,
    "mua_hang": _mua_hang,
    "nhap_hang": _mua_hang,
    "chi_phi": _chi_phi,
    "chi_tien": _chi_phi,
    "khach_ghi_no": _khach_ghi_no,
    "ghi_no_khach_hang": _khach_ghi_no,
    "thu_no_khach": _thu_no_khach,
    "thu_no_khach_hang": _thu_no_khach,
    "ghi_no_nha_cung_cap": _ghi_no_ncc,
    "ghi_no_ncc": _ghi_no_ncc,
    "ncc_ghi_no": _ghi_no_ncc,
    "tra_no_nha_cung_cap": _tra_no_ncc,
    "thu_no_nha_cung_cap": _tra_no_ncc,
    "tra_no_ncc": _tra_no_ncc,
}

UNKNOWN_INTENT_TOKENS = {
    "",
    "khac",
    "khác",
    "other",
    "unknown",
    "unknown_intent",
    "none",
    "null",
    "undefined",
    "unrecognized",
    "khong_xac_dinh",
}

# Các mã intent ngoài phạm vi v1 (nếu LLM cũ/ảo giác sinh ra sẽ bị chặn và báo rõ)
OUT_OF_SCOPE_INTENTS = {
    "them_san_pham",
    "sua_san_pham",
    "xoa_san_pham",
    "tim_san_pham",
    "xem_san_pham",
    "kiem_kho",
    "nhap_kho",
    "xuat_kho",
    "hang_hong",
    "bao_cao",
    "chot_so",
}


def normalize_intent(intent: Any) -> str:
    """Chuẩn hóa mã intent thô từ LLM; mọi giá trị rỗng/lạ/ngoài danh sách đều quy về 'khac'."""
    if not isinstance(intent, str):
        return "khac"
    cleaned = intent.strip().lower()
    if cleaned in UNKNOWN_INTENT_TOKENS:
        return "khac"
    if cleaned in HANDLERS:
        return cleaned
    return "khac"


class IntentRouter:
    """
    Router chỉ chịu trách nhiệm định tuyến đúng 7 intent giao dịch cốt lõi của v1 -> handler.
    Mọi intent không xác định hoặc nằm ngoài danh mục đều trả về status='unknown_intent'.
    """

    @staticmethod
    def get_handler(intent: Optional[str]):
        if not isinstance(intent, str):
            return None
        return HANDLERS.get(intent.strip().lower())

    @staticmethod
    def is_supported(intent: Optional[str]) -> bool:
        return IntentRouter.get_handler(intent) is not None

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
                "status": "unknown_intent",
                "code": "UNKNOWN_INTENT",
                "user_id": user_id,
                "intent": "khac",
                "message": (
                    "Mình chưa xác định được nghiệp vụ từ câu nói này. "
                    "Hiện trợ lý giọng nói hỗ trợ 7 nghiệp vụ: bán hàng, mua/nhập hàng, chi phí, "
                    "ghi nợ khách, thu nợ khách, ghi nợ nhà cung cấp và trả nợ nhà cung cấp."
                ),
            }

        sig = inspect.signature(handler.handle)
        kwargs = {
            "user_id": user_id,
            "entities": entities,
            "text": text,
            "intent": intent.strip().lower(),
        }
        if "business_type" in sig.parameters:
            kwargs["business_type"] = business_type

        return await handler.handle(**kwargs)
