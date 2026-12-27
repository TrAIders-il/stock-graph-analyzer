"""add report_views (saved filters of the Reports page) and an index for date ranges

Revision ID: 20261227_01
Revises: 20261224_01
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261227_01"
down_revision: Union[str, Sequence[str], None] = "20261224_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "report_views",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "name"),
    )
    op.create_index("ix_trades_user_closed", "trades", ["user_id", "closed_ts"])


def downgrade() -> None:
    op.drop_index("ix_trades_user_closed", table_name="trades")
    op.drop_table("report_views")
