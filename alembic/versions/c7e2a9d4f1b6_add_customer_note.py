"""add note to Customer

Mô tả ngắn để phân biệt khách trùng tên ("bán bún", "nhà số 12"). Supplier đã có sẵn cột note.

Revision ID: c7e2a9d4f1b6
Revises: a1b2c3d4e5f6
Create Date: 2026-12-25 17:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c7e2a9d4f1b6'
down_revision: Union[str, None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Customer"
COLUMN = "note"


def _columns() -> set:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return set()
    return {c["name"] for c in inspector.get_columns(TABLE)}


def upgrade() -> None:
    cols = _columns()
    if cols and COLUMN not in cols:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(255), nullable=True))


def downgrade() -> None:
    if COLUMN in _columns():
        op.drop_column(TABLE, COLUMN)
