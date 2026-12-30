"""create Chat_Message, Chat_Read

Nhắn tin giữa chủ và nhân viên trong một cửa hàng. Chỉ thêm bảng mới, không đụng bảng cũ.

Revision ID: b8d3f6a1c5e7
Revises: a6c4e8b2d0f3
Create Date: 2026-12-29 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b8d3f6a1c5e7'
down_revision: Union[str, None] = 'a6c4e8b2d0f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MESSAGE, READ = "Chat_Message", "Chat_Read"


def _exists(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _user(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), **kw)


def _increasing_id() -> dict:
    """TiDB nhiều máy cấp số theo từng khối riêng, tin sau có thể mang số nhỏ hơn tin trước. Bắt cấp số tăng dần."""
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return {}
    version = str(bind.execute(sa.text("SELECT VERSION()")).scalar())
    return {"mysql_AUTO_ID_CACHE": "1"} if "tidb" in version.lower() else {}


def upgrade() -> None:
    if not _exists(MESSAGE):
        op.create_table(
            MESSAGE,
            sa.Column("message_id", sa.Integer(), primary_key=True, autoincrement=True),
            _user("owner_user_id", nullable=False),
            _user("sender_user_id", nullable=False),
            _user("recipient_user_id", nullable=True, index=True),
            sa.Column("client_id", sa.String(40), nullable=False),
            sa.Column("content", sa.String(1000), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("sender_user_id", "client_id", name="uq_Chat_Message_sender_client"),
            sa.Index("ix_Chat_Message_owner_message", "owner_user_id", "message_id"),
            **_increasing_id(),
        )
    if not _exists(READ):
        op.create_table(
            READ,
            _user("owner_user_id", primary_key=True),
            _user("user_id", primary_key=True),
            sa.Column("peer_user_id", sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column("last_read_id", sa.Integer(), nullable=False),
        )


def downgrade() -> None:
    for table in (READ, MESSAGE):
        if _exists(table):
            op.drop_table(table)
