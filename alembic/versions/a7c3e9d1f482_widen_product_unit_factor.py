"""Product_Unit.factor: Numeric(15,4) -> Numeric(18,8)

Số quy đổi 1 gói = 1/12 hộp, 1 g = 1/360 hộp cần nhiều hơn 4 chữ số thập phân
(trước đây lưu 0,0028 thay cho 0,002778 -> mở lại ra 357 g thay vì 360 g và trừ kho lệch ~0,8%).
Chỉ nới độ rộng cột: dữ liệu cũ giữ nguyên (0.0833 -> 0.08330000).

Revision ID: a7c3e9d1f482
Revises: d4f1b6c8e305
Create Date: 2026-12-18 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e9d1f482'
down_revision: Union[str, None] = 'd4f1b6c8e305'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Product_Unit"
COLUMN = "factor"


def _scale() -> Union[int, None]:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    for c in inspector.get_columns(TABLE):
        if c["name"] == COLUMN:
            return getattr(c["type"], "scale", None)
    return None


def upgrade() -> None:
    scale = _scale()
    if scale is None or scale >= 8:
        return
    op.alter_column(
        TABLE, COLUMN,
        existing_type=sa.Numeric(15, 4),
        type_=sa.Numeric(18, 8),
        existing_nullable=False,
    )


def downgrade() -> None:
    scale = _scale()
    if scale is None or scale <= 4:
        return
    # Giá trị có hơn 4 số lẻ sẽ bị làm tròn khi thu hẹp cột
    op.alter_column(
        TABLE, COLUMN,
        existing_type=sa.Numeric(18, 8),
        type_=sa.Numeric(15, 4),
        existing_nullable=False,
    )
