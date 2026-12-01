"""add performance composite indexes and remove redundant indexes

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-11-26 02:42:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


NEW_INDEXES = [
    ("Transaction", "ix_transaction_user_date", ["user_id", "transaction_date"]),
    ("Transaction", "ix_transaction_user_payment_date", ["user_id", "payment_status", "transaction_date"]),
    ("Inventory_Transaction", "ix_inv_tx_user_product_created", ["user_id", "product_id", "created_at"]),
    ("Inventory_Transaction", "ix_inv_tx_user_type_created", ["user_id", "inventory_type", "created_at"]),
    ("Debt", "ix_debt_user_dir_status", ["user_id", "direction", "status"]),
    ("Debt", "ix_debt_user_created", ["user_id", "created_at"]),
    ("Product", "ix_product_user_active", ["user_id", "is_active"]),
    ("Product", "ix_product_user_name", ["user_id", "product_name"]),
    ("system_logs", "ix_system_logs_level_created", ["level", "created_at"]),
    ("system_logs", "ix_system_logs_step_created", ["step", "created_at"]),
    ("system_logs", "ix_system_logs_level_step_created", ["level", "step", "created_at"]),
    ("system_logs", "ix_system_logs_status_created", ["status_code", "created_at"]),
]

# Các index trùng lặp thừa (đã có UNIQUE/PRIMARY/FK index khác bao phủ)
REDUNDANT_INDEXES = [
    ("User", "idx_user_email", ["email"], False),
    ("User", "email", ["email"], True),
    ("Refresh_Token", "idx_refresh_jti", ["jti"], False),
    ("Voice_Record", "idx_voice_user_id", ["user_id"], False),
    ("Audit_Log", "ix_Audit_Log_id", ["id"], False),
]


def _existing_index_names(inspector, table_name: str) -> set[str]:
    names = {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}
    try:
        names |= {uc["name"] for uc in inspector.get_unique_constraints(table_name) if uc.get("name")}
    except NotImplementedError:
        pass
    return names


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name, index_name, columns in NEW_INDEXES:
        if table_name not in tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        if not all(c in cols for c in columns):
            continue
        existing = _existing_index_names(inspector, table_name)
        if index_name not in existing:
            op.create_index(index_name, table_name, columns, unique=False)

    for table_name, index_name, _columns, _unique in REDUNDANT_INDEXES:
        if table_name not in tables:
            continue
        existing = _existing_index_names(inspector, table_name)
        if index_name in existing:
            op.drop_index(index_name, table_name=table_name)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name, index_name, _columns in reversed(NEW_INDEXES):
        if table_name not in tables:
            continue
        existing = _existing_index_names(inspector, table_name)
        if index_name in existing:
            op.drop_index(index_name, table_name=table_name)

    for table_name, index_name, columns, unique in REDUNDANT_INDEXES:
        if table_name not in tables:
            continue
        existing = _existing_index_names(inspector, table_name)
        if index_name not in existing:
            op.create_index(index_name, table_name, columns, unique=unique)
