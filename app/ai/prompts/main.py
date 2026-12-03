# prompts/main.py
import os
import re

from app.ai.prompts.common import COMMON_RULES
from app.ai.prompts.intent import (
    INTENT_RULES,
    INTENT_TABLE,
    INTENT_DEBT,
    INTENT_EXPENSE,
    INTENT_DEBT_DIRECTION,
    INTENT_SERVICE,
)
from app.ai.prompts.entity import (
    ENTITY_RULES,
    ENTITY_CORE,
    ENTITY_PAYMENT_STATUS,
    ENTITY_PAYMENT_GUARD,
    ENTITY_EXPENSE,
)
from app.ai.prompts.output import OUTPUT_FORMAT_AND_EXAMPLES


MULTI_TURN_RULES = """
# MULTI-TURN RULES
1. Merge: Điền trường null hoặc ghi đè khi sửa đổi. Giữ nguyên giá trị cũ nếu không được nhắc tới.
2. Giữ nguyên `intent` và `type` trừ khi người dùng đổi rõ hành động (ví dụ: "nhầm, bán chứ không mua").
"""

_HEADER = "You are an AI for Vietnamese transaction logging. Parse Speech-to-Text inputs into JSON."

SYSTEM_PROMPT = f"""{_HEADER}
{COMMON_RULES}
{INTENT_RULES}
{ENTITY_RULES}
{MULTI_TURN_RULES}
{OUTPUT_FORMAT_AND_EXAMPLES}
""".strip()


# ---------------------------------------------------------------------------
# Cắt tỉa prompt theo câu nói (giảm token gửi Groq -> ít bị 429, trả lời nhanh hơn)
# Chỉ BỎ các khối quy tắc chắc chắn không liên quan; từ khóa đặt rộng để khi nghi ngờ thì vẫn gửi.
# Tắt bằng PROMPT_PRUNING=false để luôn dùng prompt đầy đủ.
# ---------------------------------------------------------------------------
_DEBT_KEYWORDS = (
    "nợ", "chịu", "ghi sổ", "trả", "thu ", "thu nợ", "thiếu", "tất toán", "gửi lại", "đưa trước",
    "đưa lại", "mang", "cọc", "thanh toán", "còn lại", "khất", "sau", "đợt",
)
_EXPENSE_KEYWORDS = (
    "chi", "trả", "đóng", "thanh toán", "tiền", "phí", "lương", "thuê", "bỏ ra", "hóa đơn", "hoá đơn",
    "điện", "nước", "gas", "xăng", "sửa", "mua", "công", "vận chuyển", "ship", "mặt bằng", "internet",
)

_PAYMENT_GUARD_STANDALONE = """
     * Câu không có dấu hiệu nợ / chịu / trả sau thì KHÔNG được ghi "PENDING" (bán / nhập hàng bình thường -> payment = null
       hoặc hình thức thanh toán người dùng nói)."""


def _has_any(text: str, keywords) -> bool:
    return any(k in text for k in keywords)


def prompt_pruning_enabled() -> bool:
    return (os.getenv("PROMPT_PRUNING", "true").strip().lower() not in ("0", "false", "no", "off"))


def build_system_prompt(text: str = "", current_date: str = None) -> str:
    """
    Dựng system prompt chỉ gồm các khối quy tắc liên quan tới câu nói.
    - Luôn gửi: chuẩn hóa STT/tiền, bảng intent + quy tắc chung, dịch vụ, thực thể sản phẩm/giá/đối tác, multi-turn, output.
    - Khối công nợ (bán nợ, hướng công nợ, trạng thái PAID/PARTIAL/PENDING): khi câu có từ liên quan nợ / trả / thu...
    - Khối chi phí (chi_phi vs trả nợ / mua hàng, category): khi câu có chi / đóng / phí / tiền / mua...
    """
    if not prompt_pruning_enabled() or not (text or "").strip():
        return get_system_prompt(current_date)

    low = " " + re.sub(r"\s+", " ", text.lower()) + " "
    debt = _has_any(low, _DEBT_KEYWORDS)
    expense = _has_any(low, _EXPENSE_KEYWORDS)

    intent = INTENT_TABLE
    if debt:
        intent += INTENT_DEBT
    if expense:
        intent += INTENT_EXPENSE
    if debt:
        intent += INTENT_DEBT_DIRECTION
    intent += INTENT_SERVICE + "\n"

    entity = ENTITY_CORE
    entity += (ENTITY_PAYMENT_STATUS + ENTITY_PAYMENT_GUARD) if debt else _PAYMENT_GUARD_STANDALONE
    if expense:
        entity += ENTITY_EXPENSE
    entity += "\n"

    prompt = f"""{_HEADER}
{COMMON_RULES}
{intent}
{entity}
{MULTI_TURN_RULES}
{OUTPUT_FORMAT_AND_EXAMPLES}
""".strip()
    if current_date:
        prompt += f"\nSystem Date: {current_date}."
    return prompt


def get_system_prompt(current_date: str = None) -> str:
    prompt = SYSTEM_PROMPT
    if current_date:
        prompt += f"\nSystem Date: {current_date}."
    return prompt
