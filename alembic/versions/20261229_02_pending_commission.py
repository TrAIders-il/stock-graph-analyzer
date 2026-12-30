"""Track pending commissions separately from confirmed zero.

Until this revision an unreported commission was stored as 0, so an old zero says nothing. It
becomes unknown (NULL) and ``commission_source`` keeps where it came from, so a later reader can
tell a zero that was never confirmed from one the broker reported.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261229_02"
down_revision = "20261229_01"
branch_labels = None
depends_on = None


def upgrade():
    # batch mode rebuilds the table on SQLite, which cannot alter a column in place
    with op.batch_alter_table("broker_executions") as table:
        table.alter_column("commission", existing_type=sa.Float(), nullable=True)
        table.add_column(sa.Column("commission_source", sa.String(length=16),
                                   server_default="reported", nullable=False))
    op.execute("UPDATE broker_executions SET commission = NULL, commission_source = 'legacy_zero' "
               "WHERE commission = 0")


def downgrade():
    op.execute("UPDATE broker_executions SET commission = 0 WHERE commission IS NULL")
    with op.batch_alter_table("broker_executions") as table:
        table.drop_column("commission_source")
        table.alter_column("commission", existing_type=sa.Float(), nullable=False)
