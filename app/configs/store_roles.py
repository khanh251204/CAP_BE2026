"""
Quyền của nhân viên trong cửa hàng: quyền vai trò STAFF + các nhóm chủ bật thêm cho từng người.

COST_READ và STORE_MANAGE không nằm trong bảng Permission (không đụng ma trận phân quyền dùng chung của Admin):
ai làm việc trên sổ của chính mình thì luôn có, nhân viên thì COST_READ tùy nhóm được bật, STORE_MANAGE không bao giờ có.
"""
from typing import Dict, FrozenSet, Iterable, List

COST_READ = "cost:read"          # giá vốn, giá nhập
STORE_MANAGE = "store:manage"    # nhân viên, tài khoản nhận tiền
OWN_STORE_PERMISSIONS = frozenset({COST_READ, STORE_MANAGE})

# title / detail hiện thẳng cho chủ quán ở màn Nhân viên
PERMISSION_GROUPS: List[Dict] = [
    {"key": "debt", "title": "Thêm khách, thu nợ", "detail": "Ghi khách mới, ghi nợ và thu tiền nợ",
     "codes": ["customer:manage", "debt:manage"]},
    {"key": "purchase", "title": "Nhập hàng", "detail": "Ghi phiếu nhập, quét hóa đơn. Thấy giá nhập",
     "codes": ["transaction:purchase", "supplier:read", "supplier:manage", COST_READ]},
    {"key": "expense", "title": "Ghi chi phí", "detail": "Tiền điện, mặt bằng, chi lặt vặt",
     "codes": ["expense:create"]},
    {"key": "product", "title": "Sửa hàng, giá bán", "detail": "Thêm hàng mới, đổi tên, đổi giá",
     "codes": ["product:create", "product:update"]},
    {"key": "stock", "title": "Kiểm kho", "detail": "Sửa số tồn, báo hàng hỏng",
     "codes": ["inventory:manage"]},
    {"key": "edit", "title": "Sửa, xóa giao dịch", "detail": "Kể cả giao dịch người khác ghi",
     "codes": ["transaction:update", "transaction:delete"]},
    {"key": "report", "title": "Xem lãi lỗ, báo cáo", "detail": "Thấy doanh thu, lợi nhuận, giá vốn",
     "codes": ["report:read", "closing:read", "supplier:read", COST_READ]},
]
GROUP_KEYS = [g["key"] for g in PERMISSION_GROUPS]

_PURCHASE = ("mua_hang", "nhap_hang")
_EXPENSE = ("chi_phi", "chi_tien")
SUPPLIER_DEBT_INTENTS = ("ghi_no_nha_cung_cap", "ncc_ghi_no", "tra_no_nha_cung_cap", "tra_no_ncc", "thu_no_nha_cung_cap")


def codes_of(groups: Iterable[str]) -> FrozenSet[str]:
    wanted = set(groups)
    return frozenset(c for g in PERMISSION_GROUPS if g["key"] in wanted for c in g["codes"])


def hidden_intents(access) -> List[str]:
    """Loại giao dịch người này không được xem trong lịch sử. Rỗng với chủ cửa hàng."""
    if access.owner_id is None:
        return []
    out: List[str] = []
    if not access.has(COST_READ):
        out += _PURCHASE
    if not (access.has("expense:create") or access.has("report:read")):
        out += _EXPENSE
    if not access.has("supplier:read"):
        out += SUPPLIER_DEBT_INTENTS
    return out
