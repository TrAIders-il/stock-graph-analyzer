"""add broker_ledgers and broker_executions

Revision ID: 20261229_01
Revises: 20261227_02
Create Date: 2026-12-29
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_01"
down_revision: Union[str, Sequence[str], None] = "20261227_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_ledgers",
        sa.Column("account", sa.String(length=128), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pending_order", sa.String(length=128), nullable=True),
        sa.Column("pending_since", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("account"),
    )
    op.create_table(
        "broker_executions",
        sa.Column("account", sa.String(length=128), nullable=False),
        sa.Column("execution_id", sa.String(length=128), nullable=False),
        sa.Column("client_order_id", sa.String(length=128), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("commission", sa.Float(), nullable=False),
        sa.Column("ts", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["account"], ["broker_ledgers.account"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("account", "execution_id"),
    )


def downgrade() -> None:
    op.drop_table("broker_executions")
    op.drop_table("broker_ledgers")
