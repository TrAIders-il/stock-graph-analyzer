"""Track pending commissions separately from confirmed zero."""
from alembic import op
import sqlalchemy as sa

revision = "20261229_02"
down_revision = "20261229_01"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("broker_executions", "commission", existing_type=sa.Float(), nullable=True)
    op.execute("UPDATE broker_executions SET commission = NULL WHERE commission = 0")


def downgrade():
    op.execute("UPDATE broker_executions SET commission = 0 WHERE commission IS NULL")
    op.alter_column("broker_executions", "commission", existing_type=sa.Float(), nullable=False)
