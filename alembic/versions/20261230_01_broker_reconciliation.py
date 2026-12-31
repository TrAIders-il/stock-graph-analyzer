"""broker_exits, broker_events, superseded executions and the reconciled cash anchor

Revision ID: 20261230_01
Revises: 20261229_02
Create Date: 2026-12-30
"""
from alembic import op
import sqlalchemy as sa

revision = "20261230_01"
down_revision = "20261229_02"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("broker_ledgers") as table:
        table.add_column(sa.Column("opening_cash", sa.Float(), nullable=True))
    with op.batch_alter_table("broker_executions") as table:
        table.add_column(sa.Column("superseded_by", sa.String(length=128), nullable=True))
    op.create_table(
        "broker_exits",
        sa.Column("account", sa.String(length=128), nullable=False),
        sa.Column("trade_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("stop_price", sa.Float(), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="0", nullable=False),
        sa.Column("detail", sa.Text(), server_default="", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account"], ["broker_ledgers.account"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("account", "trade_id"),
    )
    op.create_table(
        "broker_events",
        sa.Column("account", sa.String(length=128), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("ts", sa.Float(), nullable=False),
        sa.Column("ratio", sa.Float(), nullable=True),
        sa.Column("cash", sa.Float(), server_default="0", nullable=False),
        sa.Column("note", sa.Text(), server_default="", nullable=False),
        sa.ForeignKeyConstraint(["account"], ["broker_ledgers.account"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("account", "event_id"),
    )


def downgrade():
    op.drop_table("broker_events")
    op.drop_table("broker_exits")
    with op.batch_alter_table("broker_executions") as table:
        table.drop_column("superseded_by")
    with op.batch_alter_table("broker_ledgers") as table:
        table.drop_column("opening_cash")
