"""add bot_switches (turn a bot off or on in the app, no redeploy)

Revision ID: 20261220_01
Revises: 20261217_01
Create Date: 2026-12-20
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261220_01"
down_revision: Union[str, Sequence[str], None] = "20261217_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bot_switches",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("trader", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "trader"),
    )
    op.create_index(op.f("ix_bot_switches_user_id"), "bot_switches", ["user_id"],
                    unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_bot_switches_user_id"), table_name="bot_switches")
    op.drop_table("bot_switches")
