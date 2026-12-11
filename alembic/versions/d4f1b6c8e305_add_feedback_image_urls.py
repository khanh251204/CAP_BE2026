"""Feedback: thêm image_urls (hình người dùng gửi kèm góp ý)

Lưu danh sách link Cloudinary dạng JSON text, tối đa 3 hình. Cho phép NULL:
góp ý cũ không có hình.

Revision ID: d4f1b6c8e305
Revises: c3e8a5d1f204
Create Date: 2026-12-11 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4f1b6c8e305'
down_revision: Union[str, None] = 'c3e8a5d1f204'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "Feedback"


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if "image_urls" not in existing:
        op.add_column(TABLE, sa.Column("image_urls", sa.Text(), nullable=True))


def downgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    if "image_urls" in existing:
        op.drop_column(TABLE, "image_urls")
