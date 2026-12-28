"""create Store_Member, Store_Invite

Nhân viên dùng chung sổ của chủ cửa hàng.

Revision ID: f1b5d7c9a2e4
Revises: e9a4d2c6b8f3
Create Date: 2026-12-26 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1b5d7c9a2e4'
down_revision: Union[str, None] = 'e9a4d2c6b8f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MEMBER, INVITE = "Store_Member", "Store_Invite"


def _exists(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _user(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, **kw)


def upgrade() -> None:
    if not _exists(MEMBER):
        op.create_table(
            MEMBER,
            sa.Column("member_id", sa.Integer(), primary_key=True, autoincrement=True),
            _user("user_id", unique=True),
            _user("owner_user_id", index=True),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("granted_groups", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
    if not _exists(INVITE):
        op.create_table(
            INVITE,
            sa.Column("invite_id", sa.Integer(), primary_key=True, autoincrement=True),
            _user("owner_user_id", unique=True),
            sa.Column("code", sa.String(6), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    for table in (INVITE, MEMBER):
        if _exists(table):
            op.drop_table(table)
