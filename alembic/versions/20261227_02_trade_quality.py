"""add trade_outcomes, bot_decisions, worker_sessions and trades.release

Revision ID: 20261227_02
Revises: 20261227_01
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261227_02"
down_revision: Union[str, Sequence[str], None] = "20261227_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trade_outcomes",
        sa.Column("trade_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["trade_id"], ["trades.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("trade_id"),
    )
    op.create_table(
        "bot_decisions",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("ticker", sa.String(length=32), nullable=False),
        sa.Column("bot", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("first_ts", sa.Float(), nullable=False),
        sa.Column("last_ts", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day", "ticker", "bot"),
    )
    op.create_table(
        "worker_sessions",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("first_scan", sa.Float(), nullable=False),
        sa.Column("last_scan", sa.Float(), nullable=False),
        sa.Column("scans", sa.Integer(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("covered_s", sa.Float(), nullable=False),
        sa.Column("longest_gap_s", sa.Float(), nullable=False),
        sa.Column("release", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("day"),
    )
    op.add_column("trades", sa.Column("release", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("trades", "release")
    op.drop_table("worker_sessions")
    op.drop_table("bot_decisions")
    op.drop_table("trade_outcomes")
