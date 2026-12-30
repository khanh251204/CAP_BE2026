"""create Legal_Document, Legal_Consent

Các bản điều khoản và nhật ký đồng ý. Chỉ thêm bảng mới, không đụng bảng cũ.

Revision ID: c6e9a1d4f7b3
Revises: b4d8f0a2c6e1
Create Date: 2026-12-30 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = 'c6e9a1d4f7b3'
down_revision: Union[str, None] = 'b4d8f0a2c6e1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DOCUMENT, CONSENT = "Legal_Document", "Legal_Consent"


def _exists(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    if not _exists(DOCUMENT):
        op.create_table(
            DOCUMENT,
            sa.Column("document_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("doc_type", sa.String(30), nullable=False),
            sa.Column("version", sa.String(20), nullable=False),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("content", sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), nullable=False),
            sa.Column("change_note", sa.String(500), nullable=True),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("effective_at", sa.DateTime(), nullable=True),
            sa.Column("published_at", sa.DateTime(), nullable=True),
            sa.Column("published_by", sa.Integer(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("doc_type", "version", name="uq_Legal_Document_type_version"),
        )
    if not _exists(CONSENT):
        op.create_table(
            CONSENT,
            sa.Column("consent_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("User.user_id", ondelete="CASCADE"), nullable=False),
            sa.Column("document_id", sa.Integer(), sa.ForeignKey("Legal_Document.document_id"), nullable=False, index=True),
            sa.Column("purpose", sa.String(30), nullable=False),
            sa.Column("granted", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_Legal_Consent_user_purpose", CONSENT, ["user_id", "purpose"])


def downgrade() -> None:
    for table in (CONSENT, DOCUMENT):
        if _exists(table):
            op.drop_table(table)
