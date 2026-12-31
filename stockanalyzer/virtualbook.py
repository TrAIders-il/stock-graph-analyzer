"""Virtual paper-trading book.

Every position is virtual ($1,000 stake each) but tracked against real prices:
manual buys ("me") and strategy bots trade side by side, and every close is
stored with the full prediction snapshot (score, setup, kind, failed checks,
signals, indicators, verdict…) so the algorithm can be judged and improved
from evidence.

Position lifecycle:
    pending  — armed breakout order; activates when price crosses `trigger`
    open     — live position; auto-closes at stop (conservative) or target,
               or expires at market after ~1.5× the horizon in calendar days
    closed   — final; carries exit price, reason and realized P&L

Persistence goes through :class:`~stockanalyzer.db.repositories.trades.TradeRepository`
(SQLAlchemy, PostgreSQL in production — see ``DATABASE_URL``). Every function is
scoped to one owner via the keyword-only ``user_id`` and takes an optional
``now`` for deterministic tests.
"""
from __future__ import annotations

import time
import uuid

from . import costs
from .db.repositories.trades import TradeRepository, _agg, trade_stats

STAKE_USD = costs.STAKE_USD

_REPOSITORY = TradeRepository()


def _owner(user_id: str | None) -> str:
    if not user_id:
        raise ValueError("user_id is required")
    return user_id


def load(*, user_id: str) -> list[dict]:
    return _REPOSITORY.list(_owner(user_id))


# Traders that are people, not bots: the once-a-day rule below doesn't apply to them.
HUMAN_TRADERS = frozenset({"me"})


def _et_day_start(now: float | None) -> float:
    """Epoch seconds of 00:00 US/Eastern on the day of ``now``."""
    import pandas as pd
    ts = pd.Timestamp(now if now is not None else time.time(), unit="s", tz="UTC")
    return ts.tz_convert("America/New_York").normalize().timestamp()


def has_open(ticker: str, trader: str, *, user_id: str, now: float | None = None) -> bool:
    """True when ``trader`` may not open ``ticker`` now: it holds an open or pending
    position there, or, for a bot, it already entered ``ticker`` today (ET).

    A bot trades a ticker at most once per session: after a stop-out it does not
    buy the same ticker again until the next day (owner's rule, 2026-11-02). Every
    bot entry path (live radar, radar worker, replay) checks this before opening.
    ``now`` is the decision time (the replay passes its bar clock).

    A bot its owner switched off in the app (``bot_switches``) may not open
    anything either; a person (``HUMAN_TRADERS``) is never switched off."""
    owner = _owner(user_id)
    if _REPOSITORY.has_open(owner, ticker, trader):
        return True
    if trader not in HUMAN_TRADERS:
        from . import bot_switches
        if not bot_switches.is_enabled(trader, user_id=owner):
            return True
    return (trader not in HUMAN_TRADERS
            and _REPOSITORY.entered_since(owner, ticker, trader, _et_day_start(now)))


def open_position(*, ticker: str, trader: str, entry: float, stop: float,
                  target: float, kind: str = "immediate",
                  trigger: float | None = None, horizon_days: int = 3,
                  stake: float = STAKE_USD, snapshot: dict | None = None,
                  managed: bool = False, hold_weekend: bool = False,
                  entry_rvol: float | None = None, init_stop: float | None = None,
                  now: float | None = None, quote_ts: float | None = None,
                  user_id: str) -> dict | None:
    """Open a virtual position (or a pending breakout order).

    A bot's trade must be worth its fee: when the profit at target after the
    round-trip fee is too small (``costs.entry_check``) nothing is opened and None is
    returned. The bot is not used up for the day; a later, better entry may pass.
    A person (``HUMAN_TRADERS``) is never refused. Every position carries the fee
    (``fee_usd``) and the modeled execution cost (``drag_per_share`` in its snapshot), and
    its P&L is net of both. Manual positions too: they are simulated fills like a bot's.

    ``snapshot`` carries the full decision context — signals, indicators,
    verdict, swing checks, recommendation — stored in normalized DB tables
    for post-hoc analysis. ``managed`` marks a row whose exit is run by
    ``manage`` (the Gap-and-Go A/B); ``init_stop`` pins the original 1R. ``quote_ts``: when
    the price behind the decision was observed; no older print can mark the position.
    """
    now = now or time.time()
    status = "pending" if (kind == "breakout_wait" and trigger) else "open"
    import math
    if stake is None or not math.isfinite(stake) or stake <= 0:
        return None
    stake = round(float(stake), 2)
    entry, stop, target = (round(float(x), 4) for x in (entry, stop, target))
    if trader not in HUMAN_TRADERS:
        if horizon_days == 1:
            import pandas as pd
            from . import session
            stamp = pd.Timestamp(now, unit="s", tz="UTC")
            if stamp >= session.entry_cutoff(stamp):
                return None
    from .traders import BASED_ON
    # Everything a later reader needs to price this trade again without guessing. The
    # notional is entry x shares, the strategy version is the row's ``release`` and the
    # economic idea its ``cohort_id``.
    qty = round(stake / entry, 4) if entry else 0.0
    if not math.isfinite(qty) or qty <= 0:
        return None
    fee = costs.round_trip_fee(qty)
    if quote_ts is not None:
        snapshot = {**(snapshot or {}), "quote_ts": float(quote_ts)}
    snapshot = {**(snapshot or {}), "execution_version": 2, "fee_model": "interactive-israel-usd", "side": "long",
                "drag_per_share": costs.round_trip_cost(entry),
                "fee_schedule": {"per_order": fee / 2, "round_trip": fee},
                "costs_in_fill": False, "based_on": BASED_ON.get(trader),
                "initial_stop": stop, "intent_ts": (snapshot or {}).get("intent_ts", now)}
    if (trader not in HUMAN_TRADERS
            and not costs.entry_check(entry, stop, target, stake).ok):
        return None
    trade = dict(
        id=uuid.uuid4().hex[:10], ticker=ticker.upper(), trader=trader,
        status=status, kind=kind,
        opened_ts=now, opened=time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
        activated_ts=(None if status == "pending" else now),
        entry=round(entry, 4), stop=round(stop, 4), target=round(target, 4),
        trigger=(round(trigger, 4) if trigger else None),
        stake=round(stake, 2),
        shares=qty,
        horizon_days=int(horizon_days),
        managed=bool(managed), hold_weekend=bool(hold_weekend),
        entry_rvol=(round(float(entry_rvol), 3) if entry_rvol is not None else None),
        init_stop=round(float(init_stop if init_stop is not None else stop), 4),
        snapshot=snapshot or {},
        exit_price=None, close_reason=None, closed=None,
        pnl_pct=0.0, pnl_usd=0.0, fee_usd=fee,
    )
    return _REPOSITORY.insert(_owner(user_id), trade, context=snapshot,
                              reserve_since=None if trader in HUMAN_TRADERS else _et_day_start(now))


def close_position(pid: str, exit_price: float | None, reason: str = "manual",
                   now: float | None = None, *, user_id: str) -> dict | None:
    """Sell an open position at ``exit_price``. Without a price it stays open and None is
    returned. A pending order is cancelled instead, whatever the price."""
    return _REPOSITORY.close(_owner(user_id), pid, exit_price, reason, now)


def cancel_order(pid: str, now: float | None = None, *, user_id: str) -> dict | None:
    """Cancel a pending order. It never sells: None when the order has filled meanwhile (the
    position stays open) or is already closed."""
    return _REPOSITORY.close(_owner(user_id), pid, None, "cancelled", now)


def mark(ticker: str, price: float, now: float | None = None,
         *, user_id: str, crossed=False) -> list[dict]:
    """Mark a ticker's positions to ``price``: activate pending breakout orders,
    auto-close stop/target hits (stop wins on ambiguity), expire stale trades.
    A ``Print`` older than the newest one a position has seen is ignored for it.
    Returns the positions whose status changed (for toasts)."""
    return _REPOSITORY.mark(_owner(user_id), ticker, price, now, crossed=crossed)


def manage(ticker: str, price: float, reports=None, trend_change=None,
           now: float | None = None, *, user_id: str,
           friday_flat: bool | None = None, only_id=None) -> list[dict]:
    """Run best-practice exit management on this ticker's MANAGED positions
    (breakeven/trail/trend-test-tighten/weekend-flat). Call after marking the current print.
    ``friday_flat`` overrides the market-calendar check (tests)."""
    return _REPOSITORY.manage(_owner(user_id), ticker, price, reports, trend_change,
                              now, friday_flat=friday_flat, only_id=only_id)


def has_any_open(ticker: str, *, user_id: str) -> bool:
    """True if any trader holds an open/pending position in this ticker."""
    return _REPOSITORY.has_any_open(_owner(user_id), ticker)


def stats(positions: list[dict] | None = None, *, user_id: str | None = None) -> dict:
    """Per-trader / per-setup / per-score-band aggregates over closed trades.

    Pass ``positions`` (e.g. an already-loaded book) to aggregate in memory;
    otherwise the owner's book is read from the database."""
    if positions is not None:
        return trade_stats(positions)
    return _REPOSITORY.stats(_owner(user_id))


# What each trader's rule is — shown beside its row so the report card reads on
# its own. Unknown traders still get a row (labelled "?"), never dropped.
TRADER_RULES = {
    "me": "manual 📒 Virtual BUY",
    "bot-GO": "swing plan, strict GO only",
    "bot-70": "swing plan, score ≥70 immediate (not GO)",
    "bot-BRK": "swing plan, armed breakout_wait orders (retired 2026-11-26)",
    "bot-gap-fixed": "Gap-and-Go ORB, fixed stop/target (retired 2026-11-26)",
    "bot-gap-mgd": "Gap-and-Go ORB, managed exit",
    "rev-trend-touch": "reversal @ support, daily uptrend, first touch (retired 2026-11-02)",
    "rev-trend-confirm": "reversal @ support, daily uptrend, confirmed reclaim",
    "rev-strong-touch": "reversal @ strong support, any trend, first touch",
    "rev-strong-confirm": "reversal @ strong support, any trend, confirmed reclaim (retired 2026-11-02)",
    "rev-trend-vol": "rev-trend-confirm with a volatility stop, R:R ≥ 1.5, no entry after 11:00",
    "rev-strong-vol": "rev-strong-touch with a volatility stop, R:R ≥ 1.5, no entry after 11:00",
    "sb-am-bias": "ICT Silver Bullet (long), 09:30–10:30 FVG, daily bias up",
    "sb-mkt": "sb-am-bias, only with QQQ on the trade's side of its open",
    "xfade-dbl-bottom": "extension-fade double bottom, neckline break, 1R target",
    "xfade-chop": "xfade-dbl-bottom, only when 5-min ADX(14) < 20 (a range)",
    "xfade-early-1r": "xfade-dbl-bottom bought earlier, at the close that confirms the second "
                      "low, 1R target",
    "bot-gap-score": "bot-gap-mgd's entries, sized by the entry score with sector: weak = no "
                     "trade, medium = $1,000, strong = $2,000",
    "xfade-score": "xfade-dbl-bottom's entries, sized by the entry score with sector: weak = "
                   "no trade, medium = $1,000, strong = $2,000",
    "lvl-52w-s2": "fade the stock's 52-week high/low at a round number (inverse ETF at "
                  "the high), stop 2% beyond, trail: breakeven at +1R, then broken levels",
}


def _month(ts) -> str:
    try:
        return time.strftime("%Y-%m", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def unrealized_usd(position: dict, price: float | None) -> float | None:
    """Mark-to-market $ of an OPEN position as if it were sold now, after its round-trip
    fee and execution cost; None when unpriced or not open.

    Pending (armed) orders hold no shares yet, so they carry no unrealized P&L."""
    if position.get("status") != "open" or not price:
        return None
    return round(costs.open_pnl(position, price).net_usd, 2)


def bot_report(positions: list[dict], prices: dict[str, float] | None = None) -> dict:
    """Complete per-trader picture of the book — every trader, nothing truncated.

    ``rows``: one per trader with closed results (cancelled excluded from
    win/loss, counted separately), live open/armed counts, unrealized $ on
    priced open positions and realized + unrealized total. ``gross_usd``, ``fees_usd``
    and ``drag_usd`` are the parts of ``realized_usd`` (``costs.booked_pnl``).
    ``months``: realized $ per trader per close month (``YYYY-MM``).
    ``unpriced``: open positions with no fresh price (their unrealized is
    unknown, not zero)."""
    prices = prices or {}
    by_trader: dict[str, list[dict]] = {}
    for p in positions:
        by_trader.setdefault(p["trader"], []).append(p)

    rows: list[dict] = []
    months: dict[str, dict[str, float]] = {}
    unpriced = 0
    for trader, items in sorted(by_trader.items()):
        closed = [p for p in items if p["status"] == "closed"
                  and p.get("close_reason") != "cancelled"]
        cancelled = sum(1 for p in items if p["status"] == "closed"
                        and p.get("close_reason") == "cancelled")
        live = [p for p in items if p["status"] == "open"]
        armed = [p for p in items if p["status"] == "pending"]
        unreal = 0.0
        for p in live:
            u = unrealized_usd(p, prices.get(p["ticker"]))
            if u is None:
                unpriced += 1
            else:
                unreal += u
        agg = _agg(closed)
        parts = [part for p in closed if (part := costs.booked_pnl(p))]
        last = max((p.get("closed_ts") or 0 for p in closed), default=0)
        rows.append(dict(
            trader=trader, rule=TRADER_RULES.get(trader, "?"),
            closed=agg["n"], wins=agg["wins"], losses=agg["losses"],
            win_rate=agg["win_rate"], avg_pnl_pct=agg["avg_pnl_pct"],
            realized_usd=agg["total_pnl_usd"],
            gross_usd=round(sum(p.gross_usd for p in parts), 2),
            fees_usd=round(sum(p.fee_usd for p in parts), 2),
            drag_usd=round(sum(p.drag_usd or 0.0 for p in parts), 2),
            open=len(live), armed=len(armed), cancelled=cancelled,
            unrealized_usd=round(unreal, 2),
            total_usd=round(agg["total_pnl_usd"] + unreal, 2),
            last_close=_month(last) if last else None,
        ))
        for p in closed:
            m = _month(p.get("closed_ts") or p.get("opened_ts"))
            cell = months.setdefault(trader, {})
            cell[m] = round(cell.get(m, 0.0) + p["pnl_usd"], 2)
    return dict(rows=rows, months=months, unpriced=unpriced)


def algorithm_correctness(*, user_id: str, exclude: frozenset[str] = frozenset()) -> dict:
    """Idea-level report (deduped across bots) — judge the algorithm's calls.

    Collapses every trader that took one plan into a single idea (``idea_id``),
    so the win rate reflects the engine's decisions rather than how many bots
    copied them. An idea is judged on its fixed-exit trades; one with only managed
    trades (Gap-and-Go since bot-gap-fixed retired) on those, flagged
    ``managed_exit``. ``exclude``: traders to leave out (the app passes the retired
    bots, so the idea view judges only the bots that exist now)."""
    return _REPOSITORY.algorithm_correctness(_owner(user_id), exclude=exclude)


def managed_vs_fixed(*, user_id: str) -> dict:
    """Paired Gap-and-Go A/B: managed exit vs fixed exit on the same ORB idea.

    Pairs ``bot-gap-mgd`` with ``bot-gap-fixed`` by ``cohort_id`` — the answer to
    "is the bot smarter with the adaptive exit behaviors?" isolated from entry
    quality."""
    return _REPOSITORY.managed_vs_fixed(_owner(user_id))


def losing_trade_patterns(*, user_id: str) -> dict:
    """Most-failed checks, common signals and mean indicators among losers."""
    return _REPOSITORY.losing_trade_patterns(_owner(user_id))


def closed_trades(*, user_id: str) -> list[dict]:
    """Closed, non-cancelled positions (newest first)."""
    return _REPOSITORY.closed_trades(_owner(user_id))
