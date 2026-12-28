"""AI subscription dates, AI_Usage_Daily

Hạn gói AI (User_AI_Feature.subscribed_at, expires_at) và số câu AI mỗi quán dùng trong ngày.
DB dùng chung với v1.2 đã có sẵn hai cột ngày: chỉ thêm phần còn thiếu, không đụng dữ liệu đang có.

Revision ID: a6c4e8b2d0f3
Revises: f1b5d7c9a2e4
Create Date: 2026-12-27 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a6c4e8b2d0f3'
down_revision: Union[str, None] = 'f1b5d7c9a2e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FEATURE, USAGE = "User_AI_Feature", "AI_Usage_Daily"


def upgrade() -> None:
    db = sa.inspect(op.get_bind())
    have = {c["name"] for c in db.get_columns(FEATURE)}
    for name in ("subscribed_at", "expires_at"):
        if name not in have:
            op.add_column(FEATURE, sa.Column(name, sa.DateTime(), nullable=True))
    if "expires_at" not in have:
        op.create_index("ix_User_AI_Feature_expires_at", FEATURE, ["expires_at"])
    if not db.has_table(USAGE):
        op.create_table(
            USAGE,
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), primary_key=True),
            sa.Column("usage_date", sa.Date(), primary_key=True),
            sa.Column("used_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )


def downgrade() -> None:
    # Giữ hai cột ngày: có thể đã có từ trước migration này
    if sa.inspect(op.get_bind()).has_table(USAGE):
        op.drop_table(USAGE)
