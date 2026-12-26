"""add portfolio_bots (the long-term portfolio bot accounts, shared by every user)

Revision ID: 20261224_01
Revises: 20261130_01
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261224_01"
down_revision: Union[str, Sequence[str], None] = "20261130_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_bots",
        sa.Column("bot", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("last_day", sa.String(length=10), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("bot"),
    )


def downgrade() -> None:
    op.drop_table("portfolio_bots")
