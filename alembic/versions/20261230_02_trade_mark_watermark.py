"""trades.last_mark_ts: the newest print a position was marked with; trades.idea_id: the trading
opportunity, filled for the trades already there; and the held symbols the worker has no fresh
price for

Revision ID: 20261230_02
Revises: 20261230_01
Create Date: 2026-12-30
"""
import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

from alembic import op
import sqlalchemy as sa

revision = "20261230_02"
down_revision = "20261230_01"
branch_labels = None
depends_on = None


def _idea_id(ticker, opened_ts, horizon_days, snapshot):
    """``TradeRepository``'s rule on the day of this migration."""
    snapshot = snapshot or {}
    underlying = snapshot.get("underlying")
    if underlying in (None, "", "?"):
        underlying = (ticker or "").upper()
    side = "short" if (snapshot.get("leverage") or 1) < 0 else "long"
    setup, zone = snapshot.get("setup") or "", ZoneInfo("America/New_York")
    signal = datetime.fromtimestamp(float(opened_ts), zone)
    if snapshot.get("fill_bar"):
        signal = datetime.fromisoformat(snapshot["fill_bar"])
        signal = signal if signal.tzinfo else signal.replace(tzinfo=zone)
    if setup == "gap_and_go_orb" or (horizon_days or 1) > 1:
        when = signal.astimezone(zone).strftime("%Y-%m-%d")
    else:
        when = str(int(signal.timestamp() // 300))
    return hashlib.sha1("|".join((underlying, side, setup, when)).encode()).hexdigest()[:12]


def _fill_ideas():
    trades = sa.table("trades", sa.column("id", sa.String), sa.column("ticker", sa.String),
                      sa.column("opened_ts", sa.Float), sa.column("horizon_days", sa.Integer),
                      sa.column("snapshot", sa.JSON), sa.column("idea_id", sa.String))
    bind = op.get_bind()
    rows = bind.execute(sa.select(trades.c.id, trades.c.ticker, trades.c.opened_ts,
                                  trades.c.horizon_days, trades.c.snapshot)).all()
    if rows:
        bind.execute(trades.update().where(trades.c.id == sa.bindparam("key"))
                     .values(idea_id=sa.bindparam("idea")),
                     [{"key": r.id, "idea": _idea_id(r.ticker, r.opened_ts, r.horizon_days, r.snapshot)}
                      for r in rows])


def upgrade():
    op.add_column("trades", sa.Column("last_mark_ts", sa.Float(), nullable=True))
    op.add_column("trades", sa.Column("idea_id", sa.String(64), nullable=True))
    op.create_index("ix_trades_idea_id", "trades", ["idea_id"])
    if not op.get_context().as_sql:            # an offline script has no rows to read
        _fill_ideas()
    op.add_column("worker_status", sa.Column("unwatched", sa.JSON(), nullable=True))
    op.add_column("worker_status", sa.Column("watched_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("worker_status", "watched_at")
    op.drop_column("worker_status", "unwatched")
    op.drop_index("ix_trades_idea_id", "trades")
    op.drop_column("trades", "idea_id")
    op.drop_column("trades", "last_mark_ts")
