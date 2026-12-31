"""Unattended, user-scoped radar worker.

The Streamlit UI configures persisted radar membership. This module executes those
radars independently so scans and virtual bots continue without a browser session.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Protocol

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from stockanalyzer import (etf_links, scored_bots, session as market_session, setup_bots,
                           swingwatch, virtualbook, workerstatus)
from stockanalyzer.setups import orb, reversal
from stockanalyzer.analysis.daycard import _intraday_frame, build_day_card
from stockanalyzer.data.schema import Print, Timeframe
from stockanalyzer.explain import UseCase
from stockanalyzer.explain.swing import build_swing_plan
from stockanalyzer.strategy import SwingPace
from stockanalyzer.verdict.aggregate import build_verdict
from stockanalyzer.db.repositories.paper_trades import PaperTradeRepository
from stockanalyzer.db.repositories.trades import TradeRepository
from stockanalyzer.db.session import transaction_scope

logger = logging.getLogger(__name__)
_LEASE_NAME = "stockanalyzer-radar-worker"


@contextmanager
def worker_lease(engine) -> Iterator[bool]:
    """Hold a PostgreSQL session advisory lock for one worker process."""
    if engine.dialect.name != "postgresql":
        yield True
        return
    connection = engine.connect()
    acquired = False
    try:
        acquired = bool(connection.scalar(
            text("SELECT pg_try_advisory_lock(hashtext(:name))"),
            {"name": _LEASE_NAME},
        ))
        yield acquired
    finally:
        if acquired:
            connection.execute(
                text("SELECT pg_advisory_unlock(hashtext(:name))"),
                {"name": _LEASE_NAME},
            )
        connection.close()


class AssignmentRepository(Protocol):
    def list_assignments(self) -> list[tuple[str, str]]: ...


@dataclass(frozen=True)
class CycleReport:
    assignments: int
    tickers_analyzed: int
    failures: int


@dataclass(frozen=True)
class ProcessReport:
    notice_level: int | None
    paper_recorded: bool
    opened: int
    changed: int


def write_heartbeat(path: Path, *, now: float | None = None) -> None:
    """Atomically record worker liveness for the container health check."""
    timestamp = time.time() if now is None else float(now)
    temporary = path.with_name(path.name + ".tmp")      # two threads, two files
    temporary.write_text(f"{timestamp}\n", encoding="utf-8")
    temporary.replace(path)


def write_heartbeat_and_status(path: Path) -> None:
    """The container heartbeat file, plus the shared status row the app displays.

    The file is written first and the database write runs on its own thread, so a slow
    or hung database can never delay the file the container health check reads."""
    write_heartbeat(path)
    workerstatus.beat_in_background()


def heartbeat_is_healthy(
    path: Path, *, now: float | None = None, max_age: float = 120.0
) -> bool:
    try:
        timestamp = float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    current = time.time() if now is None else float(now)
    return 0 <= current - timestamp <= max_age


@contextmanager
def heartbeat_writer(
    path: Path,
    stop: threading.Event,
    *,
    interval: float = 60.0,
    write: Callable[[Path], None] = write_heartbeat_and_status,
) -> Iterator[threading.Thread]:
    """Write heartbeats until the worker's lifecycle stop event is set."""
    def run() -> None:
        write(path)
        while not stop.wait(interval):
            write(path)

    thread = threading.Thread(target=run, name="radar-heartbeat", daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        stop.set()
        thread.join()


def run_cycle(
    repository: AssignmentRepository,
    *,
    analyze: Callable[[str], object],
    process: Callable[[str, str, object, datetime], object],
    clock: Callable[[], datetime],
) -> CycleReport:
    """Analyze each unique ticker once and apply it to every owning user right away, each at
    the time ``clock`` shows then. A long watchlist takes minutes to analyze: with one time
    for the whole cycle, a price could look fresh long after it was observed."""
    assignments = repository.list_assignments()
    owners: dict[str, list[str]] = {}
    for user_id, ticker in assignments:
        owners.setdefault(ticker, []).append(user_id)
    analyzed = failures = 0
    for ticker, users in owners.items():
        try:
            result = analyze(ticker)
            analyzed += 1
        except Exception:
            failures += 1
            logger.exception("radar analysis failed ticker=%s", ticker)
            continue
        for user_id in users:
            try:
                process(user_id, ticker, result, clock())
            except Exception:
                failures += 1
                logger.exception("radar processing failed user=%s ticker=%s", user_id, ticker)
    return CycleReport(len(assignments), analyzed, failures)


def _decision_report(result):
    for timeframe in (Timeframe.D5, Timeframe.D1, Timeframe.M1):
        report = result.reports.get(timeframe)
        if report is not None:
            return report
    return None


def _sentiment_score(result) -> float | None:
    sentiment = getattr(result, "sentiment", None)
    return sentiment.score if sentiment is not None and sentiment.available else None


def build_radar_plan(result):
    report = _decision_report(result)
    if report is None:
        return None
    sentiment = _sentiment_score(result)
    investor_pct = round((build_verdict(result.reports, sentiment).score + 1) / 2 * 100)
    return build_swing_plan(
        report,
        UseCase.BUY,
        SwingPace.FAST,
        all_reports=result.reports,
        context={"investor_pct": investor_pct, "sentiment": sentiment},
    )


def _price_of(result) -> float | None:
    quote = getattr(result, "quote", None)
    if quote is not None and quote.price:
        return float(quote.price)
    for timeframe in (Timeframe.D1, Timeframe.D5, Timeframe.M1):
        report = result.reports.get(timeframe)
        if report is not None:
            price = float(report.meta.get("last_close", 0))
            if price:
                return price
    return None


def opening_range(result, asof: datetime):
    frame = _intraday_frame(getattr(result, "reports", None))
    quote = getattr(result, "quote", None)
    previous_close = quote.prev_close if quote is not None else None
    return orb.opening_range(frame, previous_close, asof)


def _is_extended(plan) -> bool:
    emerging = getattr(plan, "emerging", None)
    return bool(emerging and (
        emerging.extended or "distribution_risk" in emerging.flags
    ))


def _plan_snapshot(plan, reports=None) -> dict:
    snapshot = {
        "score": plan.score,
        "label": plan.score_label,
        "setup": plan.setup,
        "kind": plan.kind,
        "rr": plan.rr,
        "daily_atr_pct": plan.daily_atr_pct,
        "guidance": plan.guidance,
        "failed_checks": [
            check.name for check in plan.checks
            if check.weight and not check.ok and not check.na
        ],
        "checks": [
            {
                "name": check.name,
                "ok": check.ok,
                "na": check.na,
                "detail": check.detail,
                "weight": check.weight,
            }
            for check in plan.checks
        ],
        "reasons": list(plan.reasons),
        "bias": plan.bias.value,
        "confidence": getattr(plan, "confidence", None),
        "entry_note": plan.entry_note,
        "atr_source": plan.atr_source,
        "fast_mover": plan.fast_mover,
    }
    if reports:
        timeframe_data = {}
        for timeframe, report in reports.items():
            key = timeframe.value if hasattr(timeframe, "value") else str(timeframe)
            signals = [
                {
                    "name": signal.name,
                    "direction": signal.direction.value,
                    "strength": round(signal.strength, 3),
                    "category": signal.category,
                    "evidence": signal.evidence,
                }
                for signal in report.signals
            ]
            indicators = {}
            for column in (
                "close", "sma20", "sma50", "sma200", "ema20", "rsi", "macd",
                "macd_signal", "macd_hist", "stoch_k", "stoch_d", "atr", "adx",
                "plus_di", "minus_di", "bb_upper", "bb_lower",
            ):
                if column in report.df.columns:
                    series = report.df[column].dropna()
                    if not series.empty:
                        indicators[column] = round(float(series.iloc[-1]), 4)
            timeframe_data[key] = {
                "signals": signals,
                "bias_score": report.bias_score,
                "trend_dir": report.trend.direction.value,
                "indicators": indicators,
            }
        snapshot["timeframes"] = timeframe_data
    return snapshot


def _gap_snapshot(orange, decision) -> dict:
    return {
        "setup": "gap_and_go_orb",
        "kind": "immediate",
        "score": None,
        "label": "Gap-and-Go",
        "rr": decision.rr,
        "daily_atr_pct": None,
        "guidance": decision.reason,
    }


def _open_position(user_id: str, *, quote=None, **kwargs) -> dict | None:
    """``quote``: the quote the decision was priced on. Its own time goes into the trade,
    so a later reader (the broker router) knows how old the price was."""
    ticker = kwargs["ticker"]
    trader = kwargs["trader"]
    kwargs["snapshot"] = {**(kwargs.get("snapshot") or {}),
                          "quote_ts": getattr(quote, "observed_ts", None),
                          "quote_source": getattr(quote, "source", None)}
    if not swingwatch.assignment_is_active(ticker, user_id=user_id):
        return None
    if virtualbook.has_open(ticker, trader, user_id=user_id, now=kwargs.get("now")):
        return None
    with transaction_scope(join_existing=True) as session:
        try:
            with session.begin_nested():
                trade = virtualbook.open_position(user_id=user_id, **kwargs)
                session.flush()
                return trade
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            sqlite_duplicate = (
                "UNIQUE constraint failed: trades.user_id, trades.ticker, trades.trader"
                in str(exc.orig)
            )
            if constraint != "uq_trade_active_owner_ticker_trader" and not sqlite_duplicate:
                raise
            # The partial unique index is the final duplicate guard if the UI and
            # worker race between has_open() and the candidate flush.
            logger.info(
                "radar bot open raced with active position user=%s ticker=%s trader=%s",
                user_id, ticker, trader,
            )
            return None


def claim_notice_and_record(
    user_id: str, ticker: str, score: int | float, record: dict
) -> tuple[tuple[int, str] | None, bool]:
    """Claim a notice and append its journal row in one transaction."""
    with transaction_scope(join_existing=True):
        if not swingwatch.assignment_is_active(ticker, user_id=user_id):
            return None, False
        notice = swingwatch.claim_notice(ticker, score, user_id=user_id)
        if notice is None:
            return None, False
        payload = {**record, "level": notice[0]}
        payload.setdefault(
            "source_id", f"radar:{ticker}:{notice[0]}:{str(payload.get('date', ''))[:10]}"
        )
        return notice, PaperTradeRepository().insert(user_id, payload)


def run_automatic_bots(user_id: str, ticker: str, plan, result, orange, asof) -> list[dict]:
    """Run swing and Gap-and-Go bots for one persisted radar owner."""
    if market_session.market_phase(asof) == "opening_range":
        return []
    opened: list[dict] = []
    price = _price_of(result)
    reports = result.reports

    if orange is not None and price and reports:
        decision = orb.gap_and_go_signal(
            orange, _intraday_frame(reports), price, asof
        )
        if decision.fired:
            # bot-gap-fixed (the fixed-exit twin) retired 2026-11-26.
            for trader, managed in (("bot-gap-mgd", True),):
                trade = _open_position(
                    user_id,
                    quote=getattr(result, "quote", None),
                    ticker=ticker,
                    trader=trader,
                    entry=decision.entry,
                    stop=decision.stop,
                    target=decision.target,
                    kind="immediate",
                    horizon_days=1,
                    managed=managed,
                    entry_rvol=decision.rvol,
                    init_stop=decision.stop,
                    snapshot=_gap_snapshot(orange, decision),
                    now=asof.timestamp(),
                )
                if trade is not None:
                    opened.append(trade)
            twin = (scored_bots.live_verdict("bot-gap-mgd", ticker, reports, user_id, asof)
                    if opened else None)
            if twin is not None:
                trade = _open_position(
                    user_id,
                    quote=getattr(result, "quote", None),
                    ticker=ticker,
                    trader=twin.bot.name,
                    entry=decision.entry,
                    stop=decision.stop,
                    target=decision.target,
                    kind="immediate",
                    horizon_days=1,
                    stake=twin.stake,
                    managed=True,
                    entry_rvol=decision.rvol,
                    init_stop=decision.stop,
                    snapshot=twin.snapshot(_gap_snapshot(orange, decision)),
                    now=asof.timestamp(),
                )
                if trade is not None:
                    opened.append(trade)

    if not getattr(plan, "actionable", True) or _is_extended(plan):
        return opened
    rules = (
        ("bot-GO", lambda candidate: candidate.go),
        ("bot-70", lambda candidate: (
            candidate.score >= 70
            and candidate.kind == "immediate"
            and not candidate.go
            and candidate.actionable
            and not _is_extended(candidate)
        )),
        # bot-BRK (breakout_wait, score ≥ 55) retired 2026-11-26.
    )
    for trader, condition in rules:
        if not condition(plan):
            continue
        trade = _open_position(
            user_id,
            quote=getattr(result, "quote", None),
            ticker=ticker,
            trader=trader,
            entry=price if plan.kind == "immediate" and price else plan.entry,
            stop=plan.stop,
            target=plan.target1,
            kind=plan.kind,
            trigger=plan.trigger,
            horizon_days=3,
            snapshot=_plan_snapshot(plan, reports),
            now=asof.timestamp(),
        )
        if trade is not None:
            opened.append(trade)
    return opened


def _reversal_snapshot(decision) -> dict:
    return {
        "setup": "reversal_support",
        "kind": "immediate",
        "score": None,
        "label": f"Reversal @ support ({decision.variant})",
        "rr": decision.rr,
        "daily_atr_pct": None,
        "guidance": decision.reason,
    }


def run_reversal_bots(user_id: str, ticker: str, result, asof) -> list[dict]:
    """Run every reversal-at-support variant for one radar owner."""
    if market_session.market_phase(asof) == "opening_range":
        return []
    price = _price_of(result)
    if result is None or not price:
        return []
    reports = result.reports
    card = build_day_card(reports, price)
    if card is None:
        return []
    higher_trend = None
    for timeframe in (Timeframe.M1, Timeframe.M6, Timeframe.Y1):
        report = reports.get(timeframe)
        if report is not None:
            higher_trend = report.trend.direction
            break
    quote = getattr(result, "quote", None)
    previous_close = quote.prev_close if quote is not None else None
    frame = _intraday_frame(reports)
    opened = []
    for config in reversal.REVERSAL_VARIANTS:
        decision = reversal.reversal_signal(
            card, frame, price, higher_trend, previous_close, asof, config
        )
        if not decision.fired:
            continue
        trade = _open_position(
            user_id,
            quote=getattr(result, "quote", None),
            ticker=ticker,
            trader=decision.variant,
            entry=decision.entry,
            stop=decision.stop,
            target=decision.target,
            kind="immediate",
            horizon_days=1,
            snapshot=_reversal_snapshot(decision),
            now=asof.timestamp(),
        )
        if trade is not None:
            opened.append(trade)
    return opened


def run_setup_bots(user_id: str, ticker: str, result, asof) -> list[dict]:
    """Run every ``setups/`` variant (Silver Bullet, Double Bottom, Level fade) as its
    own bot, on completed 5-minute bars (``stockanalyzer.setup_bots``). In the opening
    range only the setups marked ``OPENING_RANGE_OK`` read."""
    opening_range = market_session.market_phase(asof) == "opening_range"
    if result is None or not getattr(result, "reports", None):
        return []
    reports = result.reports
    d1, y1 = reports.get(Timeframe.D1), reports.get(Timeframe.Y1)
    if d1 is None or getattr(d1, "df", None) is None or not len(d1.df):
        return []
    quote = getattr(result, "quote", None)
    ctx = setup_bots.live_context(
        d1.df, y1.df if y1 is not None else None,
        getattr(quote, "prev_close", None), asof,
        market=setup_bots.market_frame(), **setup_bots.reference(ticker, user_id))
    opened = []
    for intent in setup_bots.decisions(ctx, opening_range=opening_range):
        decision = setup_bots.live_fill(intent, ctx, quote, asof)
        if not decision:
            continue
        trade = _open_position(
            user_id,
            quote=getattr(result, "quote", None),
            ticker=ticker,
            trader=decision.variant,
            entry=decision.entry,
            stop=decision.stop,
            target=decision.target,
            kind="immediate",
            horizon_days=1,
            managed=setup_bots.is_managed(decision),
            snapshot=setup_bots.snapshot(decision, ctx.decision_at), now=asof.timestamp(),
        )
        if trade is None:
            continue
        opened.append(trade)
        # ctx.asof is the fill bar's start: score only what was known before the fill
        twin = scored_bots.live_verdict(decision.variant, ticker, reports, user_id, ctx.asof)
        if twin is None:
            continue
        trade = _open_position(
            user_id,
            quote=getattr(result, "quote", None),
            ticker=ticker,
            trader=twin.bot.name,
            entry=decision.entry,
            stop=decision.stop,
            target=decision.target,
            kind="immediate",
            horizon_days=1,
            stake=twin.stake,
            managed=setup_bots.is_managed(decision),
            snapshot=twin.snapshot(setup_bots.snapshot(decision, ctx.decision_at)), now=asof.timestamp(),
        )
        if trade is None:
            continue
        opened.append(trade)
    return opened


def process_analysis(user_id: str, ticker: str, result, asof: datetime) -> ProcessReport:
    """Apply one shared market analysis to one radar owner, always explicitly scoped."""
    # This is only an inexpensive prefilter. The locked check below is authoritative.
    if not swingwatch.assignment_is_active(ticker, user_id=user_id):
        return ProcessReport(None, False, 0, 0)
    # Commit protection independently, even if plan construction later fails.
    changed = []
    price = setup_bots.current_price(getattr(result, "quote", None), asof)
    if result is None:
        return ProcessReport(None, False, 0, 0)
    if price:
        changed = virtualbook.mark(ticker, price, user_id=user_id)
        decision = _decision_report(result) if hasattr(result, "reports") else None
        changed.extend(virtualbook.manage(ticker, price, getattr(result, "reports", None),
                                          getattr(decision, "trend_change", None), user_id=user_id))
    plan = build_radar_plan(result)
    if plan is None:
        return ProcessReport(None, False, 0, len(changed))
    orange = opening_range(result, asof)
    with transaction_scope() as session:
        if not swingwatch.lock_active_assignment(session, ticker, user_id=user_id):
            return ProcessReport(None, False, 0, 0)
        notice, recorded = claim_notice_and_record(
            user_id, ticker, plan.score,
            {
                "ts": asof.timestamp(),
                "date": asof.isoformat(),
                "ticker": ticker,
                "score": plan.score,
                "label": plan.score_label,
                "kind": plan.kind,
                "setup": plan.setup,
                "entry": plan.entry,
                "stop": plan.stop,
                "target": plan.target1,
                "rr": plan.rr,
                "trigger": plan.trigger,
                "horizon_days": 3,
                "guidance": plan.guidance,
                "status": "open",
                "result_pct": 0.0,
            },
        )
        if not price or market_session.market_phase(asof) not in ("opening_range", "regular"):
            return ProcessReport(notice[0] if notice else None, recorded, 0, len(changed))
        opened = run_automatic_bots(user_id, ticker, plan, result, orange, asof)
        opened += run_reversal_bots(user_id, ticker, result, asof)
        opened += run_setup_bots(user_id, ticker, result, asof)
        return ProcessReport(
            notice[0] if notice else None, recorded, len(opened), len(changed)
        )


def _positive_seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


RECENT_MARK_S = 90.0        # a position marked this recently is watched


def protection_heartbeat(heartbeat: Path) -> Path:
    """The protection thread's own liveness file, beside the worker's."""
    return heartbeat.with_name(heartbeat.name + "-protection")


def protection_pass(provider=None, now=None) -> list[str]:
    """Mark every held and pending symbol once, whatever the radar does.

    It needs no plan, no radar assignment and no successful analysis. A symbol without a
    fresh price is returned, not guessed: its stop is not being watched. One symbol's
    failure never keeps the others from their exits. A bar's price carries the bar's start,
    so it never acts after a quote the radar already saw inside that bar; the symbol then
    counts as watched only while that quote is recent (``RECENT_MARK_S``)."""
    from sqlalchemy import select
    from .db.models import Trade
    from .db.session import session_scope
    from .data.providers import get_provider
    def clock():
        return now if now is not None else market_session.now_et()

    if market_session.market_phase(clock()) not in ("regular", "opening_range"):
        return []
    with session_scope() as db:
        rows = list(db.execute(select(Trade.ticker, Trade.user_id, Trade.last_mark_ts).where(
            Trade.status.in_(("open", "pending")))))
    held: dict[str, dict[str, float]] = {}
    for ticker, owner, seen in rows:            # the oldest of an owner's marks on it
        marks = held.setdefault(ticker, {})
        marks[owner] = min(marks.get(owner, float("inf")), seen or 0.0)
    provider = provider or get_provider()
    blind = []
    for ticker, owners in sorted(held.items()):
        try:
            df = provider.fetch_cached(ticker, Timeframe.D1, live_mode=True)
            when = clock().timestamp()          # read after the fetch, which can be slow
            stamp = df.index[-1].timestamp() if len(df) else 0.0
            price = Print(df.close.iloc[-1], stamp) if 0 <= when - stamp < 300 else None
        except Exception:
            logger.exception("protection price failed for %s", ticker)
            blind.append(ticker)
            continue
        for owner, seen in owners.items():
            try:
                if price is not None and price.observed_ts >= seen:
                    virtualbook.mark(ticker, price, now=when, user_id=owner)
                elif when - seen >= RECENT_MARK_S:      # nothing newer checked it either
                    blind.append(ticker)
            except Exception:
                logger.exception("protection mark failed for %s", ticker)
                blind.append(ticker)
    return sorted(set(blind))


def protect_positions(stop, interval, beat: Callable[[], None] | None = None):
    """Run ``protection_pass`` until ``stop``. ``beat`` is called only after a pass that
    read the book, so the health check fails when exits are no longer serviced even
    while the radar loop itself is alive."""
    while not stop.is_set():
        try:
            blind = protection_pass()
            if blind:
                logger.warning("exits not watched this pass: %s", ", ".join(blind))
            workerstatus.coverage(blind)
            if beat is not None:
                beat()
        except Exception:
            logger.exception("position monitor failed")
        stop.wait(min(30.0, interval))


@contextmanager
def position_protection(stop: threading.Event, interval: float,
                        beat: Callable[[], None] | None = None) -> Iterator[threading.Thread]:
    """Run ``protect_positions`` beside the radar loop. Leaving waits for a pass in progress,
    however long it takes: the caller gives up the worker lease next, and the worker that
    takes over must not find this one still marking the book."""
    thread = threading.Thread(target=protect_positions, name="position-protection", daemon=True,
                              args=(stop, interval, beat))
    thread.start()
    try:
        yield thread
    finally:
        stop.set()
        thread.join()


def run_forever() -> int:
    """Run persisted radars until SIGTERM/SIGINT, independent of Streamlit."""
    from stockanalyzer.config import Settings
    from stockanalyzer.db.repositories.swingwatch import SwingWatchRepository
    from stockanalyzer.db.session import configure_engine
    from stockanalyzer.pipeline import analyze_ticker

    settings = Settings.from_env()
    engine = configure_engine(settings.database_url)
    interval = _positive_seconds("RADAR_WORKER_INTERVAL_SECONDS", 30.0)
    heartbeat = Path(os.getenv(
        "RADAR_WORKER_HEARTBEAT", "/tmp/radar-worker-heartbeat"
    ))
    stop = threading.Event()

    def request_stop(_signum, _frame) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    repository = SwingWatchRepository()

    with worker_lease(engine) as acquired:
        if not acquired:
            logger.error("another radar worker already holds the database lease")
            return 2
        logger.info("radar worker started interval_seconds=%s", interval)
        with position_protection(
                stop, interval, lambda: write_heartbeat(protection_heartbeat(heartbeat))
        ), heartbeat_writer(heartbeat, stop):
            while not stop.is_set():
                if market_session.market_phase(market_session.now_et()) != "closed":
                    # What each ticker follows, before a bot reads it or buys beside it.
                    # A held one that is no longer tracked counts too.
                    etf_links.prewarm([*repository.list_assignments(), *TradeRepository().held()])
                    report = run_cycle(
                        repository,
                        analyze=lambda ticker: analyze_ticker(
                            ticker, include_fundamentals=False, live_mode=True
                        ),
                        process=process_analysis,
                        clock=lambda: market_session.now_et().to_pydatetime(),
                    )
                    logger.info(
                        "radar cycle assignments=%s tickers=%s failures=%s",
                        report.assignments,
                        report.tickers_analyzed,
                        report.failures,
                    )
                stop.wait(interval)
    logger.info("radar worker stopped")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run persisted user radars")
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args(argv)
    heartbeat = Path(os.getenv(
        "RADAR_WORKER_HEARTBEAT", "/tmp/radar-worker-heartbeat"
    ))
    if args.healthcheck:
        try:
            max_age = _positive_seconds(
                "RADAR_WORKER_HEALTH_MAX_AGE_SECONDS", 180.0
            )
        except ValueError:
            return 1
        # Both threads must be alive: the radar, and the one that services open exits.
        return 0 if all(heartbeat_is_healthy(p, max_age=max_age)
                        for p in (heartbeat, protection_heartbeat(heartbeat))) else 1
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Read-only broker status for the Broker page, on its own thread beside the radar
    # loop: it never touches the book, and a slow or unreachable gateway never delays
    # a radar cycle. It stops when run_forever returns.
    from stockanalyzer.brokers.poller import poller_thread
    # The end-of-day report, on its own thread for the same reason: it only reads the book.
    from stockanalyzer.dailyreport import report_thread

    with poller_thread(threading.Event()), report_thread(threading.Event()):
        return run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
