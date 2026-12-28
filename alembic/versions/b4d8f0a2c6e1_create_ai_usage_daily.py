"""create AI_Usage_Daily table

Đếm số câu AI mỗi quán dùng trong ngày để nhắc / chặn theo gói. Bảng mới, không đụng dữ liệu đang có.

Revision ID: b4d8f0a2c6e1
Revises: a7c3e9d1f482
Create Date: 2026-12-27 21:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b4d8f0a2c6e1'
down_revision: Union[str, None] = 'a7c3e9d1f482'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "AI_Usage_Daily"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return

    op.create_table(
        TABLE,
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("usage_date", sa.Date(), primary_key=True),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
