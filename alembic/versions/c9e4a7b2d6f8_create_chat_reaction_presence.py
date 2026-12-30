"""create Chat_Reaction, Chat_Presence

Thả icon vào tin nhắn và lần hoạt động cuối của mỗi người. Chỉ thêm bảng mới, không đụng bảng cũ.

Revision ID: c9e4a7b2d6f8
Revises: b8d3f6a1c5e7
Create Date: 2026-12-29 23:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = 'c9e4a7b2d6f8'
down_revision: Union[str, None] = 'b8d3f6a1c5e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REACTION, PRESENCE = "Chat_Reaction", "Chat_Presence"


def _exists(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _user(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, **kw)


def upgrade() -> None:
    if not _exists(REACTION):
        op.create_table(
            REACTION,
            sa.Column("message_id", sa.Integer(), sa.ForeignKey("Chat_Message.message_id", ondelete="CASCADE"),
                      primary_key=True, autoincrement=False),
            _user("user_id", primary_key=True, autoincrement=False),
            _user("owner_user_id"),
            sa.Column("reaction", sa.String(10), nullable=True),
            sa.Column("updated_at", sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql"), nullable=False),
            sa.Index("ix_Chat_Reaction_owner_updated", "owner_user_id", "updated_at"),
        )
    if not _exists(PRESENCE):
        op.create_table(
            PRESENCE,
            _user("user_id", primary_key=True, autoincrement=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    for table in (PRESENCE, REACTION):
        if _exists(table):
            op.drop_table(table)
