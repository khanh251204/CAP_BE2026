"""Định dạng hiển thị kiểu Việt Nam cho nội dung thông báo."""


def vnd(value) -> str:
    """1000000 -> '1.000.000đ'."""
    return f"{int(float(value or 0)):,}".replace(",", ".") + "đ"
