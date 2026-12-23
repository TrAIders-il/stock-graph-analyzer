"""add trades.fee_usd (the round-trip broker fee charged to a trade's P&L)

Existing rows get 0: their stored P&L was booked without a fee and stays as it is.

Revision ID: 20261223_01
Revises: 20261222_01
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261223_01"
down_revision: Union[str, Sequence[str], None] = "20261222_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trades", sa.Column("fee_usd", sa.Float(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("trades", "fee_usd")
