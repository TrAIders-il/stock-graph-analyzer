"""PostgreSQL repository preserving the virtual-book behavior."""
from __future__ import annotations

import hashlib
import math
import time
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import object_session

from stockanalyzer.db.models import (
    EtfLink, User, Trade, TradeEvent, TradeIndicator, TradeSignal, TradeSwingCheck, TradeVerdict,
)
from stockanalyzer.db.session import session_scope
from stockanalyzer.version import release

_CONFIRM_MARGIN = 0.002


_HUMAN_TRADERS = frozenset({"me"})       # mirrors virtualbook.HUMAN_TRADERS
DAY_FLAT_BEFORE_CLOSE_MIN = 5           # a bot's day trade is flat by the close


def _day_trade_due(row, reference: float, now: float) -> bool:
    """A bot's one-day position still open 5 minutes before the close (15:55 ET, or
    12:55 on an early-close day) on (or after) the day it was filled. The replay and
    every backtest close day trades at the last regular bar; the live book used to
    keep them until the 1.5-day expiry, i.e. overnight (2026-11-10).
    ``hold_weekend`` keeps its meaning: an explicit hold."""
    if (row.trader in _HUMAN_TRADERS or (row.horizon_days or 0) > 1
            or row.hold_weekend or reference is None):
        return False
    import pandas as pd

    from stockanalyzer import session as market_session
    filled = pd.Timestamp(reference, unit="s", tz="UTC").tz_convert("America/New_York")
    cutoff = (market_session.close_time(filled)
              - pd.Timedelta(minutes=DAY_FLAT_BEFORE_CLOSE_MIN))
    return pd.Timestamp(now, unit="s", tz="UTC") >= cutoff


def _is_older(row, price) -> bool:
    """Was ``price`` observed before the newest print this position has seen? The worker, its
    protection thread and the app read prices on their own, so they can arrive out of order.
    A price without a source time (the replay's bars, in their own order) is never older."""
    seen = getattr(price, "observed_ts", None)
    return seen is not None and row.last_mark_ts is not None and seen < row.last_mark_ts


def _expired(row, reference, now):
    if row.trader in _HUMAN_TRADERS or not row.horizon_days or row.horizon_days <= 1:
        return now - reference > (row.horizon_days or 1) * 1.5 * 86400
    from stockanalyzer.data.schedule import session_end
    if reference < 1_167_609_600:  # pre-2007 legacy records outside exchange data
        return now - reference > row.horizon_days * 1.5 * 86400
    return now >= session_end(reference, row.horizon_days) - DAY_FLAT_BEFORE_CLOSE_MIN * 60


def _cohort_id(trade: dict, snapshot: dict) -> str:
    key = "|".join([
        (trade.get("ticker") or "").upper(), snapshot.get("setup") or "", trade.get("kind") or "",
        f"{float(trade.get('entry', 0)):.2f}", f"{float(trade.get('stop', 0)):.2f}",
        f"{float(trade.get('target', 0)):.2f}", trade.get("opened", "")[:10],
    ])
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _idea_id(trade: dict, snapshot: dict) -> str:
    """One trading opportunity, however many bots, funds or prices took it: the underlying,
    the direction on it, the setup, and when the signal came. A day trade's signal belongs to
    the 5-minute bar it filled in; the opening-range break and the swing plans are read all
    day, so theirs is the day. (``cohort_id`` is narrower: copies of one exact plan.)"""
    ticker = (trade.get("ticker") or "").upper()
    underlying = snapshot.get("underlying")
    if underlying in (None, "", "?"):
        underlying = ticker
    side = "short" if (snapshot.get("leverage") or 1) < 0 else "long"
    setup, zone = snapshot.get("setup") or "", ZoneInfo("America/New_York")
    signal = datetime.fromtimestamp(float(trade["opened_ts"]), zone)
    if snapshot.get("fill_bar"):
        signal = datetime.fromisoformat(snapshot["fill_bar"])
        signal = signal if signal.tzinfo else signal.replace(tzinfo=zone)
    if setup == "gap_and_go_orb" or (trade.get("horizon_days") or 1) > 1:
        when = signal.astimezone(zone).strftime("%Y-%m-%d")
    else:
        when = str(int(signal.timestamp() // 300))
    return hashlib.sha1("|".join((underlying, side, setup, when)).encode()).hexdigest()[:12]


def _dict(row: Trade) -> dict:
    return {
        "id": row.id, "ticker": row.ticker, "trader": row.trader,
        "status": row.status, "kind": row.kind, "opened_ts": row.opened_ts,
        "opened": row.opened, "activated_ts": row.activated_ts,
        "broke_out_ts": row.broke_out_ts, "entry": row.entry, "stop": row.stop,
        "target": row.target, "trigger": row.trigger_price, "stake": row.stake,
        "shares": row.shares, "horizon_days": row.horizon_days,
        "exit_price": row.exit_price, "close_reason": row.close_reason,
        "closed_ts": row.closed_ts, "closed": row.closed, "pnl_pct": row.pnl_pct,
        "pnl_usd": row.pnl_usd, "snapshot": row.snapshot or {},
        "cohort_id": row.cohort_id, "idea_id": row.idea_id,
        "init_stop": row.init_stop, "mfe_pct": row.mfe_pct,
        "mae_pct": row.mae_pct, "stop_moves": row.stop_moves,
        "managed": row.managed, "entry_rvol": row.entry_rvol,
        "hold_weekend": row.hold_weekend, "fee_usd": row.fee_usd,
        "release": row.release, "last_mark_ts": row.last_mark_ts,
    }


def _agg(rows: list[dict]) -> dict:
    wins = [p for p in rows if p["pnl_pct"] > 0]
    n = len(rows)
    return {
        "n": n, "wins": len(wins), "losses": n - len(wins),
        "win_rate": round(len(wins) / n * 100) if n else None,
        "avg_pnl_pct": round(sum(p["pnl_pct"] for p in rows) / n, 2) if n else None,
        "total_pnl_usd": round(sum(p["pnl_usd"] for p in rows), 2),
    }


def _band(score) -> str:
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "?"
    return "80+" if value >= 80 else "70–79" if value >= 70 else "60–69" if value >= 60 else "<60"


def _is_scored(trade: dict) -> bool:
    return trade["status"] == "closed" and trade.get("close_reason") != "cancelled"


def trade_stats(trades: list[dict]) -> dict:
    """Per-trader / per-setup / per-score-band aggregates over closed trades.

    Pure: pending/open and cancelled rows in ``trades`` are ignored."""
    closed = [trade for trade in trades if _is_scored(trade)]
    groups = {"traders": defaultdict(list), "setups": defaultdict(list),
              "bands": defaultdict(list)}
    for trade in closed:
        snapshot = trade.get("snapshot") or {}
        groups["traders"][trade["trader"]].append(trade)
        groups["setups"][snapshot.get("setup") or "?"].append(trade)
        groups["bands"][_band(snapshot.get("score"))].append(trade)
    return {"totals": _agg(closed), **{
        name: {key: _agg(value) for key, value in sorted(group.items())}
        for name, group in groups.items()
    }}


def _exposure(ticker: str, roots: dict, snapshot: dict | None) -> set[str]:
    """What ``ticker`` is known to follow: by its link today, and by the one it was bought
    under. Empty when neither says (no row yet, or the ``?`` of an unnamed underlying)."""
    snap = snapshot or {}
    bought = (snap.get("underlying")
              if snap.get("link_source") not in (None, "unverified", "unknown") else None)
    return {r for r in (roots.get(ticker), bought) if r and r != "?"}


class TradeRepository:
    def list(self, user_id: str) -> list[dict]:
        with session_scope() as session:
            rows = session.scalars(
                select(Trade).where(Trade.user_id == user_id).order_by(Trade.opened_ts.desc())
            ).all()
            return [_dict(row) for row in rows]

    def has_open(self, user_id: str, ticker: str, trader: str) -> bool:
        with session_scope() as session:
            return session.scalar(select(Trade.id).where(
                Trade.user_id == user_id, Trade.ticker == ticker.upper(),
                Trade.trader == trader, Trade.status.in_(("open", "pending")),
            ).limit(1)) is not None

    def entered_since(self, user_id: str, ticker: str, trader: str, since: float) -> bool:
        """True if ``trader`` had a position on ``ticker`` filled at or after ``since``
        (a pending order that never filled doesn't count)."""
        with session_scope() as session:
            return session.scalar(select(Trade.id).where(
                Trade.user_id == user_id, Trade.ticker == ticker.upper(),
                Trade.trader == trader, Trade.activated_ts >= since,
            ).limit(1)) is not None

    def held(self) -> list[tuple[str, str]]:
        """Every (owner, ticker) with an open or pending position."""
        with session_scope() as session:
            return [tuple(row) for row in session.execute(
                select(Trade.user_id, Trade.ticker).distinct().where(
                    Trade.status.in_(("open", "pending"))))]

    def has_any_open(self, user_id: str, ticker: str) -> bool:
        with session_scope() as session:
            return session.scalar(select(Trade.id).where(
                Trade.user_id == user_id, Trade.ticker == ticker.upper(),
                Trade.status.in_(("open", "pending")),
            ).limit(1)) is not None

    def insert(self, user_id: str, trade: dict, context: dict | None = None,
               *, reserve_since: float | None = None) -> dict | None:
        snapshot = context or trade.get("snapshot") or {}
        with session_scope() as session:
            if reserve_since is not None:
                # Serialize per owner, including the empty-book case. SQLite ignores
                # FOR UPDATE, so take its writer lock before reading reservations.
                if session.get_bind().dialect.name == "sqlite":
                    session.execute(update(User).where(User.id == user_id).values(id=User.id))
                else:
                    session.scalar(select(User.id).where(User.id == user_id).with_for_update())
                ticker = trade["ticker"].upper()
                links = list(session.scalars(select(EtfLink).where(EtfLink.user_id == user_id)))
                roots = {lk.etf: lk.underlying for lk in links}
                root = roots.get(ticker, ticker)
                own = next((lk for lk in links if lk.etf == ticker), None)
                trade["snapshot"] = snapshot = {**snapshot, "underlying": root,
                    "leverage": own.leverage if own else 1.0,
                    "link_source": own.source if own else "unverified"}
                held = session.execute(select(Trade.ticker, Trade.status, Trade.snapshot).where(
                    Trade.user_id == user_id, Trade.trader == trade["trader"],
                    (Trade.status.in_(("open", "pending"))) |
                    ((Trade.ticker == ticker) & (Trade.activated_ts >= reserve_since))))
                mine = _exposure(ticker, roots, snapshot)
                for symbol, status, snap in held:
                    if symbol == ticker:
                        return None
                    if status not in ("open", "pending"):
                        continue
                    theirs = _exposure(symbol, roots, snap)
                    # Two tickers are only held together when it is known that they follow
                    # different things. Nobody looked one up yet, or a geared fund does not
                    # say what it follows: the bot stands aside, as the broker router does.
                    if not mine or not theirs or mine & theirs:
                        return None
            row = Trade(
                id=trade["id"], user_id=user_id, ticker=trade["ticker"].upper(),
                trader=trade["trader"], status=trade["status"], kind=trade["kind"],
                opened_ts=trade["opened_ts"], opened=trade["opened"],
                activated_ts=trade.get("activated_ts"), broke_out_ts=trade.get("broke_out_ts"),
                entry=trade["entry"], stop=trade["stop"], target=trade["target"],
                trigger_price=trade.get("trigger"), stake=trade.get("stake", 1000),
                shares=trade.get("shares", 0), horizon_days=trade.get("horizon_days", 3),
                exit_price=trade.get("exit_price"), close_reason=trade.get("close_reason"),
                closed_ts=trade.get("closed_ts"), closed=trade.get("closed"),
                pnl_pct=trade.get("pnl_pct", 0.0) or 0.0,
                pnl_usd=trade.get("pnl_usd", 0.0) or 0.0,
                snapshot=snapshot, cohort_id=trade.get("cohort_id") or _cohort_id(trade, snapshot),
                idea_id=_idea_id(trade, snapshot),
                init_stop=float(trade.get("init_stop") or trade["stop"]),
                mfe_pct=float(trade.get("mfe_pct", 0.0) or 0.0),
                mae_pct=float(trade.get("mae_pct", 0.0) or 0.0),
                stop_moves=int(trade.get("stop_moves", 0) or 0),
                managed=bool(trade.get("managed", False)),
                entry_rvol=trade.get("entry_rvol"),
                hold_weekend=bool(trade.get("hold_weekend", False)),
                fee_usd=float(trade.get("fee_usd", 0.0) or 0.0),
                release=trade.get("release") or release(),
                last_mark_ts=snapshot.get("quote_ts"),
            )
            session.add(row)
            for timeframe, info in (snapshot.get("timeframes") or {}).items():
                for signal in info.get("signals") or []:
                    session.add(TradeSignal(
                        trade_id=row.id, timeframe=timeframe, name=signal["name"],
                        direction=signal["direction"], strength=signal["strength"],
                        category=signal["category"], evidence=signal.get("evidence"),
                    ))
                if info.get("indicators"):
                    session.add(TradeIndicator(
                        trade_id=row.id, timeframe=timeframe,
                        payload={**info["indicators"], "bias_score": info.get("bias_score"),
                                 "trend_dir": info.get("trend_dir")},
                    ))
            if snapshot.get("verdict"):
                session.add(TradeVerdict(trade_id=row.id, payload=snapshot["verdict"]))
            for check in snapshot.get("checks") or []:
                session.add(TradeSwingCheck(
                    trade_id=row.id, name=check["name"], ok=bool(check["ok"]),
                    na=bool(check.get("na", False)), detail=check.get("detail"),
                    weight=int(check.get("weight", 0)),
                ))
        return trade

    def close(self, user_id: str, trade_id: str, exit_price: float | None,
              reason: str, now: float | None = None) -> dict | None:
        now = now or time.time()
        with session_scope() as session:
            row = session.scalar(select(Trade).where(
                Trade.id == trade_id, Trade.user_id == user_id,
                Trade.status.in_(("open", "pending")),
            ).with_for_update())
            if row is None:
                return None
            if row.status == "pending":
                done = self._finish(row, None, "cancelled", now)
            elif exit_price is None:
                return None
            else:
                done = self._finish(row, exit_price, reason, now)
            if not done:
                return None
            session.flush()
            return _dict(row)

    @staticmethod
    def _claim(row: Trade) -> bool:
        """Is ``row`` still in the state this transaction read? The radar cycle, the
        protection thread and the app can all service one position at the same moment. The
        guarded UPDATE lets exactly one of them book the exit, on every database: the row
        lock of PostgreSQL makes it always succeed, and SQLite, which has no row locks,
        re-reads the state here. A lost claim leaves the first exit untouched."""
        session = object_session(row)
        if session is None:
            return True
        won = session.execute(
            update(Trade).where(Trade.id == row.id, Trade.status == row.status)
            .values(status=Trade.status)
            .execution_options(synchronize_session=False)).rowcount == 1
        if not won:
            session.refresh(row)
        return won

    @classmethod
    def _finish(cls, row: Trade, exit_price: float | None, reason: str, now: float,
                spread: float = 0.0) -> bool:
        """Close ``row`` and book its P&L ($ and %), once. A row opened under execution
        contract 2 keeps the raw fill in ``exit_price`` and pays its fee and its recorded
        drag beside it; ``spread`` is not used. An older row still closes the way it was
        opened: its own fee (0 before fees were booked), and ``spread`` off the exit price.
        ``costs.booked_pnl`` reads the parts back. False when it was already closed."""
        if exit_price is not None and (not math.isfinite(exit_price) or exit_price <= 0):
            raise ValueError("invalid exit price")
        if not cls._claim(row):
            return False
        row.status = "closed"; row.close_reason = reason; row.closed_ts = now
        row.closed = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        if exit_price is not None:
            snap = row.snapshot or {}
            if snap.get("execution_version") == 2:
                from stockanalyzer.costs import simulated_net
                drag = snap["drag_per_share"]
                net = simulated_net(row.entry, exit_price, row.shares, row.fee_usd, drag)
                row.exit_price = float(exit_price)
                row.pnl_pct = round(100 * net / (row.entry * row.shares), 2)
                row.pnl_usd = round(net, 2)
                row.snapshot = {**snap, "raw_exit": row.exit_price, "net_usd": net,
                                "execution_cost": drag * row.shares, "exit_ts": now}
                return True
            adjusted = float(exit_price) - spread
            row.exit_price = round(adjusted, 4)
            fee = row.fee_usd or 0.0
            fee_pct = fee / row.stake * 100 if row.stake else 0.0
            row.pnl_pct = round((adjusted / row.entry - 1) * 100 - fee_pct, 2)
            row.pnl_usd = round((adjusted - row.entry) * row.shares - fee, 2)
        return True

    def mark(self, user_id: str, ticker: str, price: float,
             now: float | None = None, *, crossed=False) -> list[dict]:
        if not price or not math.isfinite(price) or price <= 0:
            return []
        now = now or time.time(); changed = []
        with session_scope() as session:
            rows = session.scalars(select(Trade).where(
                Trade.user_id == user_id, Trade.ticker == ticker.upper(),
                Trade.status.in_(("open", "pending")),
            ).with_for_update()).all()
            for row in rows:
                if now < (row.activated_ts or row.opened_ts) or _is_older(row, price):
                    continue
                row.last_mark_ts = getattr(price, "observed_ts", row.last_mark_ts)
                stale = row.status == "pending" and _expired(row, row.opened_ts, now)
                if row.status == "pending":
                    if _day_trade_due(row, row.opened_ts, now) or stale:
                        if self._finish(row, None, "cancelled", now):
                            changed.append(_dict(row))
                        continue
                    trigger = row.trigger_price or row.entry
                    if row.broke_out_ts is None:
                        if price >= trigger * (1 + _CONFIRM_MARGIN):
                            row.broke_out_ts = now
                        elif stale:
                            if self._finish(row, None, "cancelled", now):
                                changed.append(_dict(row))
                        continue
                    if price <= row.stop:
                        if self._finish(row, None, "cancelled", now):
                            changed.append(_dict(row))
                    elif price <= row.entry:
                        if not crossed:
                            row.entry = min(row.entry, price)
                            if (row.snapshot or {}).get("execution_version") == 2:
                                from stockanalyzer.costs import round_trip_cost
                                row.snapshot = {**row.snapshot, "drag_per_share": round_trip_cost(row.entry)}
                        row.status = "open"; row.activated_ts = now
                        row.shares = round(row.stake / row.entry, 4)
                        if (row.snapshot or {}).get("fee_model") == "interactive-israel-usd":
                            from stockanalyzer.costs import round_trip_fee
                            row.fee_usd = round_trip_fee(row.shares)
                            row.snapshot = {**row.snapshot, "fee_schedule": {
                                "per_order": row.fee_usd / 2, "round_trip": row.fee_usd}}
                        changed.append(_dict(row))
                    elif stale:
                        if self._finish(row, None, "cancelled", now):
                            changed.append(_dict(row))
                    continue
                reference = row.activated_ts or row.opened_ts
                if price <= row.stop:
                    if self._finish(row, row.stop if crossed else price, "stop_hit", now):
                        changed.append(_dict(row))
                elif price >= row.target:
                    if self._finish(row, row.target, "target_hit", now):
                        changed.append(_dict(row))
                elif _day_trade_due(row, reference, now):
                    from stockanalyzer.manage import _SPREAD_PER_SHARE
                    if self._finish(row, price, "eod", now,
                                    spread=_SPREAD_PER_SHARE if row.managed else 0.0):
                        changed.append(_dict(row))
                elif _expired(row, reference, now):
                    if self._finish(row, price, "expired", now):
                        changed.append(_dict(row))
        return changed

    def manage(self, user_id: str, ticker: str, price: float, reports=None,
               trend_change=None, now: float | None = None,
               friday_flat: bool | None = None, only_id=None) -> list[dict]:
        """Apply adaptive exit management to this user's managed positions."""
        if not price or not math.isfinite(price) or price <= 0:
            return []
        now = now or time.time()
        if friday_flat is None:
            try:
                import pandas as pd
                from stockanalyzer import session as market_session
                friday_flat = market_session.is_friday_flat(
                    pd.Timestamp(now, unit="s", tz="UTC"))
            except Exception:
                friday_flat = False

        from stockanalyzer.manage import (
            _SPREAD_PER_SHARE, assess_position, assess_setup_trail, intraday_readout,
            setup_trail_config,
        )
        ema8, intraday_close = intraday_readout(reports)
        changed: list[dict] = []
        with session_scope() as session:
            rows = session.scalars(select(Trade).where(
                Trade.user_id == user_id, Trade.ticker == ticker.upper(),
                Trade.status == "open", Trade.managed.is_(True),
            ).with_for_update()).all()
            for row in rows:
                if (only_id is not None and row.id != only_id) or _is_older(row, price):
                    continue
                excursion = round((price / row.entry - 1) * 100, 2)
                row.mfe_pct = max(row.mfe_pct or 0.0, excursion)
                row.mae_pct = min(row.mae_pct or 0.0, excursion)
                if setup_trail_config(row.trader) is not None:
                    # a setup with its own exit (level_fade): its trail only; a day
                    # trade, so the Friday rule never applies (it is flat by the close)
                    actions = assess_setup_trail(_dict(row), reports, now)
                else:
                    actions = assess_position(
                        _dict(row), price, reports, None, trend_change, now,
                        ema8_5m=ema8, intraday_close=intraday_close,
                        is_friday_flat=bool(friday_flat),
                        hold_weekend=bool(row.hold_weekend),
                    )
                for action in actions:
                    old_stop = row.stop
                    if action.kind == "weekend_flat":
                        if not self._finish(row, price, "weekend_flat", now,
                                            spread=_SPREAD_PER_SHARE):
                            break
                        session.add(TradeEvent(
                            trade_id=row.id, ts=now, kind=action.kind,
                            detail=action.reason, price=price, old_stop=old_stop,
                            new_stop=None, fraction=action.fraction,
                        ))
                        changed.append(_dict(row))
                        break
                    if (action.new_stop is not None and row.stop < action.new_stop < price
                            and self._claim(row)):
                        row.stop = round(action.new_stop, 4)
                        row.stop_moves = (row.stop_moves or 0) + 1
                        session.add(TradeEvent(
                            trade_id=row.id, ts=now, kind=action.kind,
                            detail=action.reason, price=price, old_stop=old_stop,
                            new_stop=row.stop, fraction=None,
                        ))
                        changed.append(_dict(row))
        return changed

    def stats(self, user_id: str) -> dict:
        return trade_stats(self.closed_trades(user_id))

    def closed_trades(self, user_id: str) -> list[dict]:
        """Closed, non-cancelled trades for one user (newest first)."""
        return [trade for trade in self.list(user_id) if _is_scored(trade)]

    def losing_trade_patterns(self, user_id: str) -> dict:
        """Common failed checks / signals / indicator levels among losing trades.

        Feeds the algolab post-mortem: hypotheses to test, not conclusions."""
        with session_scope() as session:
            ids = list(session.scalars(select(Trade.id).where(
                Trade.user_id == user_id, Trade.status == "closed",
                Trade.pnl_pct < 0, Trade.close_reason != "cancelled",
            )).all())
            if not ids:
                return {"n": 0, "failed_checks": {}, "common_signals": {},
                        "avg_indicators": {}}
            count = func.count().label("cnt")
            checks = session.execute(
                select(TradeSwingCheck.name, count)
                .where(TradeSwingCheck.trade_id.in_(ids),
                       TradeSwingCheck.ok.is_(False), TradeSwingCheck.weight > 0)
                .group_by(TradeSwingCheck.name)
                .order_by(count.desc(), TradeSwingCheck.name)
            ).all()
            signals = session.execute(
                select(TradeSignal.name, TradeSignal.direction, count)
                .where(TradeSignal.trade_id.in_(ids))
                .group_by(TradeSignal.name, TradeSignal.direction)
                .order_by(count.desc(), TradeSignal.name).limit(20)
            ).all()
            payloads = session.scalars(select(TradeIndicator.payload).where(
                TradeIndicator.trade_id.in_(ids))).all()

        def mean(key: str) -> float | None:
            values = []
            for payload in payloads:
                try:
                    values.append(float((payload or {})[key]))
                except (KeyError, TypeError, ValueError):
                    continue
            return sum(values) / len(values) if values else None

        return {
            "n": len(ids),
            "failed_checks": {name: cnt for name, cnt in checks},
            "common_signals": {f"{name}:{direction}": cnt
                               for name, direction, cnt in signals},
            "avg_indicators": {"avg_rsi": mean("rsi"),
                               "avg_macd_hist": mean("macd_hist"),
                               "avg_bias": mean("bias_score")},
        }

    def algorithm_correctness(self, user_id: str, exclude: frozenset[str] = frozenset()) -> dict:
        # An idea is judged on its fixed-exit trades: a managed exit measures exit
        # management, not the call. An idea with no fixed-exit trade at all (since
        # 2026-11-26, every Gap-and-Go idea: bot-gap-mgd trades it alone) is judged on
        # its managed trades instead, flagged ``managed_exit``, so it stays in view.
        grouped: dict[str, list[dict]] = defaultdict(list)
        for trade in self.closed_trades(user_id):
            if trade["trader"] in exclude:
                continue
            grouped[trade.get("idea_id") or trade["id"]].append(trade)
        ideas = []
        for idea_id, every in grouped.items():
            trades = [t for t in every if not t.get("managed")] or every
            managed_exit = all(t.get("managed") for t in trades)
            pnls = [t["pnl_pct"] for t in trades]; snapshot = trades[0].get("snapshot") or {}
            mean = round(sum(pnls) / len(pnls), 2)
            ideas.append({"idea_id": idea_id, "ticker": trades[0]["ticker"],
                          "setup": snapshot.get("setup") or "?", "score": snapshot.get("score"),
                          "band": _band(snapshot.get("score")), "n_trades": len(trades),
                          "traders": sorted({t["trader"] for t in trades}),
                          "managed_exit": managed_exit, "idea_pnl_pct": mean, "win": mean > 0,
                          "best_pnl_pct": max(pnls), "worst_pnl_pct": min(pnls)})
        def aggregate(items):
            n = len(items); wins = sum(i["win"] for i in items)
            return {"n_ideas": n, "n_trades": sum(i["n_trades"] for i in items),
                    "wins": wins, "losses": n - wins,
                    "win_rate": round(wins / n * 100) if n else None,
                    "avg_pnl_pct": round(sum(i["idea_pnl_pct"] for i in items) / n, 2) if n else None}
        setups = defaultdict(list); bands = defaultdict(list)
        for idea in ideas:
            setups[idea["setup"]].append(idea); bands[idea["band"]].append(idea)
        return {"totals": aggregate(ideas),
                "setups": {k: aggregate(v) for k, v in sorted(setups.items())},
                "bands": {k: aggregate(v) for k, v in sorted(bands.items())},
                "ideas": sorted(ideas, key=lambda item: item["idea_pnl_pct"])}

    def managed_vs_fixed(self, user_id: str) -> dict:
        """Compare matched managed/fixed Gap-and-Go positions for one user."""
        closed = [
            trade for trade in self.closed_trades(user_id)
            if trade["trader"] in ("bot-gap-mgd", "bot-gap-fixed")
        ]
        by_cohort: dict[str, dict[str, dict]] = defaultdict(dict)
        for trade in closed:
            by_cohort[trade.get("cohort_id") or trade["id"]][trade["trader"]] = trade
        pairs = []
        for cohort_id, grouped in by_cohort.items():
            managed = grouped.get("bot-gap-mgd")
            fixed = grouped.get("bot-gap-fixed")
            if not (managed and fixed):
                continue
            pairs.append({
                "cohort_id": cohort_id, "ticker": managed["ticker"],
                "mgd_pnl_pct": managed["pnl_pct"],
                "fixed_pnl_pct": fixed["pnl_pct"],
                "delta_pct": round(managed["pnl_pct"] - fixed["pnl_pct"], 2),
                "stop_moves": managed.get("stop_moves") or 0,
                "mfe_pct": managed.get("mfe_pct") or 0.0,
                "mgd_reason": managed.get("close_reason"),
                "fixed_reason": fixed.get("close_reason"),
            })
        n = len(pairs)
        if not n:
            return {"n_pairs": 0, "mean_delta_pct": None, "mgd_win_rate": None,
                    "fixed_win_rate": None, "avg_stop_moves": None,
                    "mean_mfe_pct": None, "pairs": []}
        return {
            "n_pairs": n,
            "mean_delta_pct": round(sum(p["delta_pct"] for p in pairs) / n, 2),
            "mgd_win_rate": round(sum(p["mgd_pnl_pct"] > 0 for p in pairs) / n * 100),
            "fixed_win_rate": round(sum(p["fixed_pnl_pct"] > 0 for p in pairs) / n * 100),
            "avg_stop_moves": round(sum(p["stop_moves"] for p in pairs) / n, 2),
            "mean_mfe_pct": round(sum(p["mfe_pct"] for p in pairs) / n, 2),
            "pairs": sorted(pairs, key=lambda p: p["delta_pct"]),
        }
