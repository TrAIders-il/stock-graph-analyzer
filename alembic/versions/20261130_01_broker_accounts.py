"""add broker_accounts and broker_status (connect a broker account in the app)

Revision ID: 20261130_01
Revises: 20261126_01
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261130_01"
down_revision: Union[str, Sequence[str], None] = "20261126_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_accounts",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("broker", sa.String(length=16), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("ibkr_account", sa.String(length=32), nullable=False),
        sa.Column("ibkr_host", sa.String(length=255), nullable=True),
        sa.Column("ibkr_port", sa.Integer(), nullable=True),
        sa.Column("ibkr_client_id", sa.Integer(), nullable=True),
        sa.Column("copy_enabled", sa.Boolean(), nullable=False),
        sa.Column("linked_traders", sa.JSON(), nullable=False),
        sa.Column("max_order_usd", sa.Float(), nullable=False),
        sa.Column("daily_loss_limit_usd", sa.Float(), nullable=False),
        sa.Column("check_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "broker_status",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("connected", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("account", sa.JSON(), nullable=True),
        sa.Column("positions", sa.JSON(), nullable=False),
        sa.Column("open_orders", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("broker_status")
    op.drop_table("broker_accounts")
