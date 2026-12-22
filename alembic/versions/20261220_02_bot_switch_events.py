"""add bot_switch_events (when each bot was switched on or off)

Revision ID: 20261220_02
Revises: 20261220_01
Create Date: 2026-12-20
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261220_02"
down_revision: Union[str, Sequence[str], None] = "20261220_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bot_switch_events",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("trader", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bot_switch_events_user_id", "bot_switch_events", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_bot_switch_events_user_id", table_name="bot_switch_events")
    op.drop_table("bot_switch_events")
