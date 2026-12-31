"""SQLAlchemy schema for durable application state."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, Date, DateTime, Float, ForeignKey,
                        Index, Integer, String, Text, UniqueConstraint, text)
from sqlalchemy import event
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


ID = BigInteger().with_variant(Integer, "sqlite")


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    session_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class BrowserSession(Base):
    """A remembered sign-in: the browser holds the token, we hold only its hash."""
    __tablename__ = "browser_sessions"
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    session_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class AdminAuditEvent(Base):
    __tablename__ = "admin_audit_events"
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    target_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


@event.listens_for(Session, "before_flush")
def _admin_audit_events_are_append_only(session, _flush_context, _instances) -> None:
    if any(isinstance(item, AdminAuditEvent) for item in session.dirty | session.deleted):
        raise ValueError("Admin audit events are append-only")


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("user_id", "ticker"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SwingWatchItem(Base):
    __tablename__ = "swing_watch_items"
    __table_args__ = (UniqueConstraint("user_id", "ticker"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    last_notice_level: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class EtfLink(Base):
    """Which single-stock ETF tracks which underlying, and with what leverage.

    ``leverage`` is signed: +2 is a 2x long fund, -1 an inverse one. ``source`` is
    ``auto`` (parsed from the fund name) or ``user`` (typed in; never overwritten
    by auto-detection)."""
    __tablename__ = "etf_links"
    __table_args__ = (UniqueConstraint("user_id", "etf"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    etf: Mapped[str] = mapped_column(String(32), nullable=False)
    underlying: Mapped[str] = mapped_column(String(32), nullable=False)
    leverage: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(String(8), default="user", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BotSwitch(Base):
    """A bot the user switched off (or back on) in the app, so it opens no new trade.

    No row means on: every bot trades until its owner turns it off. A switched-off
    bot's open positions are still managed and closed; only new entries stop
    (``virtualbook.has_open``)."""
    __tablename__ = "bot_switches"
    __table_args__ = (UniqueConstraint("user_id", "trader"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    trader: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class BotSwitchEvent(Base):
    """One flip of a bot switch: who, which bot, on or off, when. Append-only, so the
    app can show when each bot was active."""
    __tablename__ = "bot_switch_events"
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    trader: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WorkerStatus(Base):
    """What a background process is doing right now, for the app to show.

    One row per process (``radar-worker``). The worker's heartbeat file lives in its
    own container, so the app cannot read it; this row is the shared copy."""
    __tablename__ = "worker_status"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    release: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    build: Mapped[str] = mapped_column(String(64), default="unknown", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    phase: Mapped[str | None] = mapped_column(String(16))
    # Held symbols whose stops the last protection pass could not check, and when it ran. A
    # live process can still have no price for a position.
    unwatched: Mapped[list | None] = mapped_column(JSON)
    watched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrokerAccount(Base):
    """A user's broker connection settings and which bots may trade on it.

    No secrets: IB Gateway holds the IBKR login. Empty host/port/client id mean
    "use the server's IBKR_HOST / IBKR_PORT / IBKR_CLIENT_ID"."""
    __tablename__ = "broker_accounts"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    broker: Mapped[str] = mapped_column(String(16), default="ibkr", nullable=False)
    mode: Mapped[str] = mapped_column(String(8), default="paper", nullable=False)
    ibkr_account: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    ibkr_host: Mapped[str | None] = mapped_column(String(255))
    ibkr_port: Mapped[int | None] = mapped_column(Integer)
    ibkr_client_id: Mapped[int | None] = mapped_column(Integer)
    copy_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    linked_traders: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    max_order_usd: Mapped[float] = mapped_column(Float, default=300.0, nullable=False)
    daily_loss_limit_usd: Mapped[float] = mapped_column(Float, default=30.0, nullable=False)
    check_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class BrokerStatus(Base):
    """What the radar worker last saw on a user's broker account, for the app to show.

    The app container can't reach the broker gateway; the worker can, so it writes
    here and the Broker page only reads."""
    __tablename__ = "broker_status"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    connected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    account: Mapped[dict | None] = mapped_column(JSON)
    positions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    open_orders: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class PortfolioBot(Base):
    """One long-term portfolio bot account (``stockanalyzer.portfoliobots``).

    These accounts are shared by every user: they trade whole stock indexes on daily
    bars, not a user's radar, so they have no ``user_id``. ``state`` is the whole
    account (cash, holdings, plan, closed trades, daily equity); only the
    portfolio-bots worker writes it."""
    __tablename__ = "portfolio_bots"
    bot: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    last_day: Mapped[str] = mapped_column(String(10), nullable=False)
    state: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DailyReport(Base):
    """One user's finished trading day, frozen by the worker after the close.

    Realized results can always be recomputed from ``trades``; what only exists here is
    the closing price (and open P&L) of the positions still held that evening."""
    __tablename__ = "daily_reports"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ReportView(Base):
    """A filter set of the Reports page that its owner saved by name."""
    __tablename__ = "report_views"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    settings: Mapped[dict] = mapped_column(JSON, nullable=False)


class ProviderRateLimit(Base):
    __tablename__ = "provider_rate_limits"
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket_date: Mapped[date] = mapped_column(Date, primary_key=True)
    request_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OhlcvBar(Base):
    __tablename__ = "ohlcv_bars"
    __table_args__ = (Index("ix_ohlcv_ticker_timeframe_time", "ticker", "timeframe", "bar_time"),)
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(16), primary_key=True)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ArchivedBar(Base):
    """One finished intraday bar, kept for good (research and backtests only).

    ``ohlcv_bars`` is a rolling cache that drops bars as they age; this table is the
    long history. Prices are split-adjusted; the app and the bots never read it."""
    __tablename__ = "archived_bars"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), primary_key=True)
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, default=0, nullable=False)


class BarArchiveState(Base):
    """How far one ticker's archive has got, so a saved range is never requested again."""
    __tablename__ = "bar_archive_state"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), primary_key=True)
    interval: Mapped[str] = mapped_column(String(8), primary_key=True)
    first_available: Mapped[date] = mapped_column(Date, nullable=False)
    covered_through: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class ApiCacheEntry(Base):
    __tablename__ = "api_cache_entries"
    cache_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (Index("ix_analysis_owner_ticker_completed", "user_id", "ticker", "completed_at"),
                      UniqueConstraint("user_id", "idempotency_key"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy: Mapped[str | None] = mapped_column(String(64))
    swing_pace: Mapped[str | None] = mapped_column(String(64))
    use_case: Mapped[str | None] = mapped_column(String(64))
    quote: Mapped[dict | None] = mapped_column(JSON)
    sentiment: Mapped[dict | None] = mapped_column(JSON)
    verdict: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    errors: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    notices: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    timeframes: Mapped[list["AnalysisTimeframe"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class AnalysisTimeframe(Base):
    __tablename__ = "analysis_timeframes"
    __table_args__ = (UniqueConstraint("analysis_run_id", "timeframe"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    analysis_run_id: Mapped[str] = mapped_column(ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    bias_score: Mapped[float] = mapped_column(Float, nullable=False)
    trend_direction: Mapped[str] = mapped_column(String(32), nullable=False)
    last_close: Mapped[float | None] = mapped_column(Float)
    bar_count: Mapped[int] = mapped_column(Integer, nullable=False)
    signals: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    levels: Mapped[dict | list] = mapped_column(JSON, default=dict, nullable=False)
    trendlines: Mapped[dict | list] = mapped_column(JSON, default=dict, nullable=False)
    trend_change: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class BrokerLedger(Base):
    """One row per real broker account: the lock that keeps two clients from spending the
    same cash, and the one order whose outcome at the broker is not confirmed yet.

    Keyed by the account (``ibkr/paper/DU123``), not by the app's user: two users may link
    the same account, and its money exists once."""
    __tablename__ = "broker_ledgers"
    account: Mapped[str] = mapped_column(String(128), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    pending_order: Mapped[str | None] = mapped_column(String(128))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Cash before the first recorded execution: account cash must stay this plus every flow.
    opening_cash: Mapped[float | None] = mapped_column(Float)


class BrokerExecution(Base):
    """A fill exactly as the broker reported it. Never changed, except that a commission
    the broker reports later is filled in, a correction marks the report it replaces, and a
    person may correct a known commission (the old amount stays in ``broker_events``).

    ``commission_source``: ``reported`` (also a confirmed zero), ``corrected``, ``pending``, or
    ``legacy_zero``: stored as 0 before the two could be told apart, so unknown."""
    __tablename__ = "broker_executions"
    account: Mapped[str] = mapped_column(
        ForeignKey("broker_ledgers.account", ondelete="CASCADE"), primary_key=True)
    execution_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    client_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    commission: Mapped[float | None] = mapped_column(Float, nullable=True)
    commission_source: Mapped[str] = mapped_column(
        String(16), default="reported", server_default="reported", nullable=False)
    ts: Mapped[float] = mapped_column(Float, nullable=False)
    superseded_by: Mapped[str | None] = mapped_column(String(128))


class BrokerExit(Base):
    """An exit or stop move that was started at the broker: written before anything is
    cancelled, so a crash or a lost connection never leaves shares nobody is watching.

    ``kind``: ``exit`` (sell what is left) | ``stop`` (move the stop).
    ``state``: ``asked`` (an exit nobody could check yet), ``started``,
    ``protected`` (it failed, but a confirmed stop works; still owed), ``emergency`` (no confirmed protection), ``done``."""
    __tablename__ = "broker_exits"
    account: Mapped[str] = mapped_column(
        ForeignKey("broker_ledgers.account", ondelete="CASCADE"), primary_key=True)
    trade_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    stop_price: Mapped[float] = mapped_column(Float, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BrokerEvent(Base):
    """What changed shares or cash without an execution: a split, a deposit, a fee, interest.
    Recorded by a person or from a broker statement, never inferred. A ``fee`` row is the
    record of a corrected commission. It moves no cash: the execution carries the amount."""
    __tablename__ = "broker_events"
    account: Mapped[str] = mapped_column(
        ForeignKey("broker_ledgers.account", ondelete="CASCADE"), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)            # split | cash | fee
    symbol: Mapped[str | None] = mapped_column(String(32))
    ts: Mapped[float] = mapped_column(Float, nullable=False)
    ratio: Mapped[float | None] = mapped_column(Float)                       # new shares per old
    cash: Mapped[float] = mapped_column(Float, default=0, server_default="0", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class Trade(Base):
    __tablename__ = "trades"
    __table_args__ = (
        Index(
            "uq_trade_active_owner_ticker_trader",
            "user_id", "ticker", "trader",
            unique=True,
            postgresql_where=text("status IN ('open', 'pending')"),
            sqlite_where=text("status IN ('open', 'pending')"),
        ),
        Index("ix_trades_user_closed", "user_id", "closed_ts"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    trader: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="open", nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), default="immediate", nullable=False)
    opened_ts: Mapped[float] = mapped_column(Float, nullable=False)
    opened: Mapped[str] = mapped_column(String(64), nullable=False)
    activated_ts: Mapped[float | None] = mapped_column(Float)
    broke_out_ts: Mapped[float | None] = mapped_column(Float)
    entry: Mapped[float] = mapped_column(Float, nullable=False)
    stop: Mapped[float] = mapped_column(Float, nullable=False)
    target: Mapped[float] = mapped_column(Float, nullable=False)
    trigger_price: Mapped[float | None] = mapped_column(Float)
    stake: Mapped[float] = mapped_column(Float, default=1000, nullable=False)
    shares: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    horizon_days: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    exit_price: Mapped[float | None] = mapped_column(Float)
    close_reason: Mapped[str | None] = mapped_column(String(64))
    closed_ts: Mapped[float | None] = mapped_column(Float)
    closed: Mapped[str | None] = mapped_column(String(64))
    pnl_pct: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    pnl_usd: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    cohort_id: Mapped[str | None] = mapped_column(String(64), index=True)     # one exact plan
    idea_id: Mapped[str | None] = mapped_column(String(64), index=True)       # one opportunity
    init_stop: Mapped[float] = mapped_column(Float, nullable=False)
    mfe_pct: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    mae_pct: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    stop_moves: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    managed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    entry_rvol: Mapped[float | None] = mapped_column(Float)
    hold_weekend: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Round-trip broker fee charged to this trade's P&L; 0 = opened before fees were booked.
    fee_usd: Mapped[float] = mapped_column(Float, default=0, server_default="0", nullable=False)
    # App version that opened the trade; NULL = opened before versions were recorded.
    release: Mapped[str | None] = mapped_column(String(32))
    # Source time of the newest print this position was marked with; an older one is ignored.
    last_mark_ts: Mapped[float | None] = mapped_column(Float)


class TradeOutcome(Base):
    """What 5-minute bars say about a closed trade (``tradequality``), or why they can't."""
    __tablename__ = "trade_outcomes"
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class BotDecision(Base):
    """One bot's day on one ticker: how far it got and what stopped it, counted.

    A daily summary, because the worker asks every bot about every ticker each scan."""
    __tablename__ = "bot_decisions"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), primary_key=True)
    bot: Mapped[str] = mapped_column(String(64), primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)      # no_signal | blocked | opened
    reason: Mapped[str] = mapped_column(Text, nullable=False)           # the last one, in words
    counts: Mapped[dict] = mapped_column(JSON, nullable=False)          # {reason: scans}
    first_ts: Mapped[float] = mapped_column(Float, nullable=False)
    last_ts: Mapped[float] = mapped_column(Float, nullable=False)


class WorkerSession(Base):
    """When the radar worker really scanned on a day, so "no trades" and "was down" differ."""
    __tablename__ = "worker_sessions"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    first_scan: Mapped[float] = mapped_column(Float, nullable=False)
    last_scan: Mapped[float] = mapped_column(Float, nullable=False)
    scans: Mapped[int] = mapped_column(Integer, nullable=False)
    failures: Mapped[int] = mapped_column(Integer, nullable=False)
    covered_s: Mapped[float] = mapped_column(Float, nullable=False)
    longest_gap_s: Mapped[float] = mapped_column(Float, nullable=False)
    release: Mapped[str] = mapped_column(String(32), nullable=False)


class TradeEvent(Base):
    __tablename__ = "trade_events"
    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    trade_id: Mapped[str] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), nullable=False, index=True)
    ts: Mapped[float] = mapped_column(Float, nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    price: Mapped[float | None] = mapped_column(Float)
    old_stop: Mapped[float | None] = mapped_column(Float)
    new_stop: Mapped[float | None] = mapped_column(Float)
    fraction: Mapped[float | None] = mapped_column(Float)


class TradeSignal(Base):
    __tablename__ = "trade_signals"
    id: Mapped[int] = mapped_column(ID, primary_key=True)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"), index=True)
    timeframe: Mapped[str] = mapped_column(String(16)); name: Mapped[str] = mapped_column(String(128))
    direction: Mapped[str] = mapped_column(String(32)); strength: Mapped[float] = mapped_column(Float)
    category: Mapped[str] = mapped_column(String(64)); evidence: Mapped[str | None] = mapped_column(Text)


class TradeIndicator(Base):
    __tablename__ = "trade_indicators"
    id: Mapped[int] = mapped_column(ID, primary_key=True)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"), index=True)
    timeframe: Mapped[str] = mapped_column(String(16)); payload: Mapped[dict] = mapped_column(JSON, default=dict)


class TradeVerdict(Base):
    __tablename__ = "trade_verdict"
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


class TradeSwingCheck(Base):
    __tablename__ = "trade_swing_checks"
    id: Mapped[int] = mapped_column(ID, primary_key=True)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128)); ok: Mapped[bool] = mapped_column(Boolean)
    na: Mapped[bool] = mapped_column(Boolean, default=False); detail: Mapped[str | None] = mapped_column(Text)
    weight: Mapped[int] = mapped_column(Integer)


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    __table_args__ = (UniqueConstraint("user_id", "source_id", name="uq_paper_trade_source"),)
    id: Mapped[int] = mapped_column(ID, primary_key=True)
    source_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    ts: Mapped[float] = mapped_column(Float); date: Mapped[str] = mapped_column(String(32))
    ticker: Mapped[str] = mapped_column(String(32), index=True); level: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON, default=dict); status: Mapped[str] = mapped_column(String(32), default="open")
    result_pct: Mapped[float] = mapped_column(Float, default=0)
