# prompts/multi_transaction.py
# Nhiều giao dịch trong một câu: dùng chung cho prompt đầy đủ (main.py) và prompt rút gọn theo gói (builder.py).
# Giữ thật ngắn: khóa Groq miễn phí từ chối hẳn yêu cầu trên 7.000 token vào, prompt đầy đủ đã sát mức đó.
from typing import FrozenSet

_RULES = """
# NHIỀU GIAO DỊCH TRONG MỘT CÂU
- Từ 2 việc ghi sổ độc lập (khác nghiệp vụ, hoặc khác khách / NCC) -> `entities`={} và thêm ở cấp ngoài "transactions":[{"text","intent","entities"}] theo thứ tự nói. `text` = chép nguyên văn đoạn của riêng việc đó; `entities` bỏ trường null, điền lại tên người nếu câu nói tắt ("chị ấy").
- Vẫn là MỘT giao dịch, KHÔNG có `transactions`: nhiều mặt hàng cùng một đơn; cách trả tiền của chính đơn đó (đưa trước, còn thiếu, chưa trả); câu tự sửa.
"""

# Chỉ kèm khi tài khoản có đủ hai nghiệp vụ trong ví dụ, tránh LLM trả nghiệp vụ ngoài gói
_EXAMPLE_INTENTS = frozenset({"ban_hang", "chi_phi"})
_EXAMPLE = """- VD: "bán 5 coca 50k với chi 200k tiền điện" -> 2 phần: {"text":"bán 5 coca 50k","intent":"ban_hang",...}, {"text":"chi 200k tiền điện","intent":"chi_phi",...}
"""

MULTI_TRANSACTION_RULES = _RULES + _EXAMPLE


def build_multi_transaction_rules(enabled: FrozenSet[str]) -> str:
    return _RULES + (_EXAMPLE if _EXAMPLE_INTENTS <= enabled else "")
