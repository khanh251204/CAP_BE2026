"""Transaction_Detail.quantity DECIMAL(15,0) -> DECIMAL(15,2) (lưu số lượng lẻ: 0.5 kg, 3.5 kg)

Revision ID: c4e7a2d9b815
Revises: a8d3f6b2c419
Create Date: 2026-12-01 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c4e7a2d9b815'
down_revision: Union[str, None] = 'a8d3f6b2c419'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Transaction_Detail"
COLUMN = "quantity"


def _current_scale():
    if op.get_context().as_sql:  # chế độ offline (--sql): không đọc được DB, luôn sinh lệnh ALTER
        return None
    for col in sa.inspect(op.get_bind()).get_columns(TABLE):
        if col["name"] == COLUMN:
            return getattr(col["type"], "scale", None)
    return None


def upgrade() -> None:
    # Mở rộng kiểu số: không mất dữ liệu cũ (số nguyên giữ nguyên giá trị)
    if _current_scale() == 2:
        return
    op.alter_column(
        TABLE, COLUMN,
        existing_type=sa.Numeric(15, 0),
        type_=sa.Numeric(15, 2),
        existing_nullable=False,
    )


def downgrade() -> None:
    # Hạ về số nguyên sẽ làm tròn các số lượng lẻ đã lưu
    if _current_scale() == 0:
        return
    op.alter_column(
        TABLE, COLUMN,
        existing_type=sa.Numeric(15, 2),
        type_=sa.Numeric(15, 0),
        existing_nullable=False,
    )
