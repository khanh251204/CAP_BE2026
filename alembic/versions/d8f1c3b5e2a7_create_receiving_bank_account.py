"""create Receiving_Bank_Account

Tài khoản ngân hàng để tạo mã QR nhận tiền (VietQR), mỗi user một tài khoản.

Revision ID: d8f1c3b5e2a7
Revises: c7e2a9d4f1b6
Create Date: 2026-12-25 21:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8f1c3b5e2a7'
down_revision: Union[str, None] = 'c7e2a9d4f1b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Receiving_Bank_Account"


def _exists() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def upgrade() -> None:
    if _exists():
        return
    op.create_table(
        TABLE,
        sa.Column("receiving_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("bank_bin", sa.String(6), nullable=False),
        sa.Column("bank_name", sa.String(50), nullable=False),
        sa.Column("account_number", sa.String(19), nullable=False),
        sa.Column("account_holder", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
