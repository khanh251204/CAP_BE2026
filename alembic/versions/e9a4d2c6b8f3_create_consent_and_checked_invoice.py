"""create User_Data_Consent, Checked_Invoice

Đồng ý xử lý dữ liệu bằng AI, và hóa đơn XML đã kiểm tra.

Revision ID: e9a4d2c6b8f3
Revises: d8f1c3b5e2a7
Create Date: 2026-12-26 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9a4d2c6b8f3'
down_revision: Union[str, None] = 'd8f1c3b5e2a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONSENT, INVOICE = "User_Data_Consent", "Checked_Invoice"


def _exists(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _user_id() -> sa.Column:
    return sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False, index=True)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"))


def upgrade() -> None:
    if not _exists(CONSENT):
        op.create_table(
            CONSENT,
            sa.Column("consent_id", sa.Integer(), primary_key=True, autoincrement=True),
            _user_id(),
            sa.Column("policy_version", sa.String(20), nullable=False),
            sa.Column("granted", sa.Boolean(), nullable=False),
            _now("created_at"),
        )
    if not _exists(INVOICE):
        op.create_table(
            INVOICE,
            sa.Column("check_id", sa.Integer(), primary_key=True, autoincrement=True),
            _user_id(),
            sa.Column("file_hash", sa.String(64), nullable=False),
            sa.Column("seller_tax_code", sa.String(20), nullable=True),
            sa.Column("form_no", sa.String(5), nullable=True),
            sa.Column("symbol", sa.String(20), nullable=True),
            sa.Column("invoice_no", sa.String(20), nullable=True),
            sa.Column("issued_date", sa.Date(), nullable=True),
            sa.Column("total_amount", sa.Numeric(18, 2), nullable=True),
            sa.Column("level", sa.String(10), nullable=False),
            sa.Column("result", sa.Text(), nullable=False),
            _now("checked_at"),
            sa.UniqueConstraint("user_id", "file_hash", name="uq_checked_invoice_user_file"),
        )


def downgrade() -> None:
    for table in (INVOICE, CONSENT):
        if _exists(table):
            op.drop_table(table)
