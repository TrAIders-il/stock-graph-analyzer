"""add archived_bars and bar_archive_state (long intraday history for research)

Revision ID: 20261222_01
Revises: 20261220_02
Create Date: 2026-12-22
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261222_01"
down_revision: Union[str, Sequence[str], None] = "20261220_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "archived_bars",
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("ticker", sa.String(length=32), nullable=False),
        sa.Column("interval", sa.String(length=8), nullable=False),
        sa.Column("bar_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("provider", "ticker", "interval", "bar_time"),
    )
    op.create_table(
        "bar_archive_state",
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("ticker", sa.String(length=32), nullable=False),
        sa.Column("interval", sa.String(length=8), nullable=False),
        sa.Column("first_available", sa.Date(), nullable=False),
        sa.Column("covered_through", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("provider", "ticker", "interval"),
    )


def downgrade() -> None:
    op.drop_table("bar_archive_state")
    op.drop_table("archived_bars")
