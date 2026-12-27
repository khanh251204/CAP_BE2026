"""
Hỏi quy đổi khi nhập hàng MỚI theo đơn vị đóng gói ("nhập 10 gói bánh phở").

Nếu tạo sản phẩm với đơn vị kho = "gói" thì định mức theo g không dùng được, mà đơn vị kho bị khóa ngay sau
giao dịch đầu tiên. Vì vậy bản nháp kèm gợi ý (spec["conversion"]) để app hỏi "1 gói bằng bao nhiêu?":
- Người dùng trả lời -> app gửi unit_conversion = {"stock_unit": "g", "factor": 500} ở bước xác nhận:
  sản phẩm được tạo theo g, kèm đơn vị quy đổi 1 gói = 500 g, giao dịch tự đổi 10 gói -> 5000 g.
- Không gửi unit_conversion -> như cũ, kho đếm theo gói.
"""
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from app.services.sales_policy import is_unit_valid, unit_key, unit_ratio

SUGGESTION_KEY = "conversion"            # gợi ý gửi cho app (trong new_product)
UNIT_CONVERSION_KEY = "unit_conversion"  # lựa chọn app gửi lại

# Đơn vị gom nhiều đơn vị bán lẻ: luôn hỏi
_BULK_UNITS = {
    "thung", "loc", "ket", "bao", "vi", "cay", "ta", "kien", "pallet", "khay", "day", "ram", "bo", "bich", "can", "binh",
}
# Hàng bán lại thường bán nguyên gói / chai / hộp -> chỉ hỏi khi là nguyên liệu (nấu món đong theo g, ml)
_SMALL_PACK_UNITS = {"goi", "chai", "hop", "tui", "hu", "lo", "lon", "bi", "cuon"}

# Nhóm hàng: (từ khóa trong tên, đơn vị kho, {đơn vị mua: các cỡ hay gặp}, các cỡ còn lại).
# Xếp từ cụ thể đến chung. Các cỡ chỉ là gợi ý để chạm nhanh, người dùng luôn nhập được số khác.
_GROUPS: List[Tuple[Tuple[str, ...], str, Dict[str, List[float]], List[float]]] = [
    (("hop giay", "hop xop", "ly nhua", "ly giay", "coc nhua", "coc giay", "ong hut", "tui nilon", "khan giay"),
     "cái", {"cay": [25, 50, 100]}, [50, 100]),
    (("trung",), "quả", {"vi": [10, 30], "khay": [30]}, [10, 30]),
    (("mi goi", "mi tom", "mi an lien", "hao hao", "omachi"), "gói", {"thung": [24, 30]}, [30]),
    (("nuoc mam", "nuoc tuong", "xi dau", "dau an", "dau hao", "giam", "sua tuoi", "ruou", "siro", "nuoc cot"),
     "ml", {"can": [1000, 2000, 5000], "chai": [500, 750, 1000], "binh": [5000, 20000]}, [500, 1000, 5000]),
    (("bia", "nuoc ngot", "coca", "pepsi", "sting", "nuoc tang luc", "redbull", "red bull", "7up", "sprite", "fanta"),
     "lon", {"thung": [24, 20, 12], "loc": [6, 4], "ket": [24, 20]}, [24, 12, 6]),
    (("nuoc suoi", "aquafina", "lavie", "nuoc khoang"), "chai", {"thung": [24, 28, 12], "loc": [6, 12]}, [24, 12]),
    (("gao", "nep"), "g", {"bao": [10000, 25000, 50000], "tui": [5000, 10000]}, [5000, 10000, 25000]),
    (("bot ngot", "mi chinh", "hat nem", "tieu", "gia vi", "bot canh"), "g", {"goi": [400, 454, 1000]}, [400, 454, 1000]),
    (("duong", "muoi", "bot mi", "bot nang", "bot chien"), "g", {"goi": [500, 1000], "bao": [10000, 25000, 50000]}, [500, 1000]),
    (("hanh", "rau", "hung que", "gia do"), "g", {"bo": [100, 200, 500]}, [100, 200, 500]),
    (("banh pho", "pho kho", "bun", "mien", "hu tieu", "banh da", "banh canh", "mi soi", "nui"),
     "g", {"goi": [400, 500, 1000]}, [400, 500, 1000]),
]


def _matches(name: str, keyword: str) -> bool:
    return f" {keyword} " in f" {name} "


def _unit_choices(stock_unit: str) -> List[str]:
    return {"g": ["g", "kg"], "ml": ["ml", "lít"]}.get(stock_unit, [stock_unit])


def suggest_conversion(name: Any, unit: Any, product_type: Optional[str]) -> Optional[Dict[str, Any]]:
    """Gợi ý quy đổi cho sản phẩm mới; None nếu đơn vị đã là đơn vị lẻ (g, kg, lon, cái...) nên không cần hỏi."""
    pack = unit_key(unit)
    is_material = str(product_type or "").upper() == "RAW_MATERIAL"
    if pack not in _BULK_UNITS and not (is_material and pack in _SMALL_PACK_UNITS):
        return None
    key = unit_key(name)
    for keywords, stock_unit, by_pack, common in _GROUPS:
        if any(_matches(key, k) for k in keywords):
            if is_unit_valid(unit, stock_unit):
                return None  # "nhập 5 lon bia": đã là đơn vị kho
            return {
                "pack_unit": str(unit).strip(), "stock_unit": stock_unit,
                "factors": by_pack.get(pack, common), "units": _unit_choices(stock_unit),
            }
    # Chưa biết nhóm hàng: không đoán cỡ, để người dùng chọn đơn vị và nhập số
    units = ["g", "kg", "ml", "lít", "cái"] if is_material else ["cái", "gói", "chai", "lon", "kg"]
    units = [u for u in units if not is_unit_valid(unit, u)]
    return {"pack_unit": str(unit).strip(), "stock_unit": units[0], "factors": [], "units": units}


def parse_conversion(raw: Any, pack_unit: Any) -> Optional[Tuple[str, Decimal]]:
    """
    Đọc unit_conversion app gửi -> (đơn vị kho, hệ số). None nếu không gửi. Sai dữ liệu -> ValueError.
    kg / lít được đưa về g / ml để khai định mức vài gam không bị làm tròn.
    """
    if not isinstance(raw, dict) or not raw:
        return None
    from app.services.product_unit_service import MAX_FACTOR_DECIMALS

    pack = " ".join(str(pack_unit or "").split())
    stock_unit = " ".join(str(raw.get("stock_unit") or "").split())
    if not pack or not stock_unit or len(stock_unit) > 50 or len(pack) > 50:
        raise ValueError("Quy đổi thiếu đơn vị. Vui lòng chọn lại.")
    try:
        factor = Decimal(str(raw.get("factor")))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Số quy đổi của 1 {pack} không hợp lệ.")
    if not factor.is_finite() or factor <= 0:
        raise ValueError(f"1 {pack} phải bằng số {stock_unit} lớn hơn 0.")
    for big, small in (("kg", "g"), ("lít", "ml")):
        if is_unit_valid(stock_unit, big):
            stock_unit, factor = small, factor * unit_ratio(big, small)
    if is_unit_valid(pack, stock_unit) or unit_ratio(pack, stock_unit) is not None:
        return None  # 1 kg = ... g: hệ thống tự đổi, không cần khai báo
    if -factor.normalize().as_tuple().exponent > MAX_FACTOR_DECIMALS:
        raise ValueError(f"Số quy đổi của 1 {pack} tối đa {MAX_FACTOR_DECIMALS} chữ số thập phân.")
    if factor >= Decimal("10000000000"):
        raise ValueError(f"Số quy đổi của 1 {pack} quá lớn.")
    return stock_unit, factor
