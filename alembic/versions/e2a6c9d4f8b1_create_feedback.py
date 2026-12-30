"""create Feedback

Đánh giá / góp ý người dùng gửi từ app. Chỉ thêm bảng mới, không đụng bảng cũ.

Revision ID: e2a6c9d4f8b1
Revises: d1f5b8c3e7a9
Create Date: 2026-12-30 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e2a6c9d4f8b1'
down_revision: Union[str, None] = 'd1f5b8c3e7a9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Feedback"


def _exists() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        TABLE,
        sa.Column("feedback_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("rating", sa.SmallInteger(), nullable=False),
        sa.Column("category", sa.String(20), nullable=False, server_default="OTHER"),
        sa.Column("title", sa.String(150), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("contact", sa.String(150), nullable=True),
        sa.Column("image_urls", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="NEW"),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("handled_by", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Index("ix_Feedback_user_id", "user_id"),
        sa.Index("ix_Feedback_status", "status"),
        sa.Index("ix_Feedback_created_at", "created_at"),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
