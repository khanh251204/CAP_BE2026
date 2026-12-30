"""create Chat_Attachment

Thông tin ảnh / video của tin nhắn. Chỉ thêm bảng mới, không đụng bảng cũ.

Revision ID: d1f5b8c3e7a9
Revises: c9e4a7b2d6f8
Create Date: 2026-12-29 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd1f5b8c3e7a9'
down_revision: Union[str, None] = 'c9e4a7b2d6f8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Chat_Attachment"


def _exists() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        TABLE,
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("Chat_Message.message_id", ondelete="CASCADE"),
                  primary_key=True, autoincrement=False),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("file_name", sa.String(64), nullable=False),
        sa.Column("mime", sa.String(30), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Index("ix_Chat_Attachment_owner_expires", "owner_user_id", "expires_at"),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
