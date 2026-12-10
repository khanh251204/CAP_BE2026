"""closing_period: lưu giá vốn, chi phí hoạt động, lợi nhuận lúc chốt

Ba số này có trong email chốt sổ nhưng trước đây chỉ tính lúc gửi, không lưu,
nên Admin không xem lại được và email gửi lại luôn ra 0. Cột cho phép NULL:
kỳ chốt cũ để trống (không khôi phục được số đã gửi).

Revision ID: c3e8a5d1f204
Revises: b7d4e2f9a1c3
Create Date: 2026-12-10 23:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3e8a5d1f204'
down_revision: Union[str, None] = 'b7d4e2f9a1c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "closing_period"
COLUMNS = ("cogs", "operating_expense", "profit")


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    for name in COLUMNS:
        if name not in existing:
            op.add_column(TABLE, sa.Column(name, sa.Numeric(15, 2), nullable=True))


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    for name in COLUMNS:
        if name in existing:
            op.drop_column(TABLE, name)
