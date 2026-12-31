"""What the bots did over a range of days, and every way to slice it. Read-only.

One idea carries every screen: the **ledger**, one line per position per day with what that
day added to it. A position held overnight counts from its last known close, as in
``dailyreport``. The total, each day, each bot, ticker, strategy or hour are sums of the
same lines, so they always agree, and the sum of the days is the result of the range.

- Money is counted per trade. How good a strategy is is judged per *idea* (``idea_id``):
  several bots can take one plan, and counting it several times would overstate the sample.
- Percentages are out of ``dailyreport.ACCOUNT_USD`` per bot, never compounded. A total is
  out of the bots active in the range, the same number on all its days.
- Costs are the fee and the modeled execution cost of each order, on the day of that order
  (``dailyreport``). "Before costs" is the result with both put back: the move between fills.
- A day without a closing price is *unknown*, never zero; its change lands on the next day
  that has a price.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from stockanalyzer import dailyreport as dr
from stockanalyzer import portfoliobots, traders
from stockanalyzer.bar_archive import is_trading_day, last_finished_session
from stockanalyzer.db.repositories.trade_quality import TradeQualityRepository

MIN_DAYS = 30           # distinct trading days before a line may be judged
STREAK = 5              # losing trades in a row worth a look
_ET = ZoneInfo(dr.ET)
UNKNOWN = "unknown"
_QUALITY = TradeQualityRepository()

# What a table can be split by: column of ``Range.rows`` -> its name on the page.
DIMENSIONS = {
    "bot": "Bot", "setup": "Strategy", "ticker": "Ticker", "kind": "Kind",
    "weekday": "Weekday (entry)", "entry_time": "Entry time", "score_band": "Score",
    "reason": "Why closed", "hold": "Held", "market": "Market that day", "gap": "Gap",
    "volume": "Volume at entry", "release": "App version",
}
MEASURES = {
    "range_usd": "Result $", "range_pct": "Result %", "win_rate": "Win % of trades", "idea_win_rate": "Win % of ideas", "avg_r": "Average R",
    "closed": "Closed trades", "ideas": "Ideas", "profit_factor": "Won per $1 lost",
    "fees_usd": "Fees $", "drag_usd": "Execution cost $", "gross_usd": "Before costs $",
    "fee_share": "Fees % of gross",
    "best_r": "Best reached, R", "worst_r": "Worst reached, R",
    "after_60_r": "60 min after exit, R",
}
# Averages over the trades that could be measured (``tradequality``).
QUALITY = ("best_r", "worst_r", "best_after_min", "held_min", "after_30_r", "after_60_r",
           "after_close_r")
_ORDER = {"weekday": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
          "score_band": ["<60", "60-69", "70-79", "80+", "none"],
          "market": ["down 1%+", "down", "flat", "up", "up 1%+", UNKNOWN],
          "gap": ["down 2%+", "small", "up 2-5%", "up 5%+", UNKNOWN],
          "volume": ["under 1x", "1-2x", "2x+", UNKNOWN]}


@dataclass(frozen=True)
class Filters:
    """Empty means everything."""
    bots: tuple[str, ...] = ()
    setups: tuple[str, ...] = ()
    tickers: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    result: str = "all"             # all | won | lost

    @classmethod
    def from_dict(cls, raw: dict) -> "Filters":
        known = {f.name for f in fields(cls)}
        return cls(**{k: tuple(v) if isinstance(v, list) else v
                      for k, v in raw.items() if k in known})

    def to_dict(self) -> dict:
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}

    def keep(self, row: dict) -> bool:
        if self.result != "all" and (not row["closed"]
                                     or (row["pnl_usd"] > 0) != (self.result == "won")):
            return False
        return all(not wanted or row[key] in wanted for wanted, key in (
            (self.bots, "bot"), (self.setups, "setup"), (self.tickers, "ticker"),
            (self.kinds, "kind")))


@dataclass
class Range:
    start: date
    end: date
    rows: pd.DataFrame              # one per position held at some moment in the range
    ledger: pd.DataFrame            # trade, day, usd (None = unknown), fee_usd, drag_usd

    def filtered(self, filters: Filters) -> "Range":
        if self.rows.empty or filters == Filters():
            return self
        keep = self.rows[[filters.keep(r) for r in self.rows.to_dict("records")]]
        return Range(self.start, self.end, keep,
                     self.ledger[self.ledger["trade"].isin(keep["id"])])


# ----------------------------------------------------------------------------- periods
def sessions(start: date, end: date) -> list[date]:
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [d for d in days if is_trading_day(d)]


def back(day: date, n: int) -> date:
    """The first of the ``n`` sessions that end at ``day`` (``day`` included if it is one)."""
    if not is_trading_day(day):
        day = dr.previous_session(day)
    for _ in range(n - 1):
        day = dr.previous_session(day)
    return day


PRESETS = ("Today", "Yesterday", "This week", "Last week", "Last 5 days", "Last 30 days",
           "This month", "Last month", "Custom")


def preset(name: str, today: date) -> tuple[date, date]:
    """First and last day. "Last 5 / 30 days" are trading days."""
    monday, first = today - timedelta(days=today.weekday()), today.replace(day=1)
    if name == "Today":
        return today, today
    if name == "Yesterday":
        day = dr.previous_session(today)
        return day, day
    if name == "This week":
        return monday, today
    if name == "Last week":
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if name == "This month":
        return first, today
    if name == "Last month":
        last = first - timedelta(days=1)
        return last.replace(day=1), last
    return back(today, 30 if name == "Last 30 days" else 5), today


def previous_period(start: date, end: date) -> tuple[date, date]:
    """As many trading days, right before."""
    n = max(len(sessions(start, end)), 1)
    last = dr.previous_session(start)
    return back(last, n), last


# ----------------------------------------------------------------------------- building
def _day(ts: float) -> date:
    return datetime.fromtimestamp(ts, _ET).date()


def _ledger(trade: dict, start: date, end: date, days: list[date],
            closes: dict[date, dict[str, float]]) -> list[dict]:
    filled = _day(trade["filled_ts"])
    sold = _day(trade["closed_ts"]) if trade["closed_ts"] is not None else None
    last = min(end, sold) if sold else end
    ticker, (fee, drag) = trade["ticker"], dr.order_costs(trade)
    held = [d for d in days if max(filled, start) <= d <= last]
    # a manual trade can be made on a day without a session
    held = sorted({*held, *(d for d in (filled, sold) if d and start <= d <= end)})
    if filled >= start:
        value: float | None = 0.0
    else:
        price = closes.get(dr.previous_session(start), {}).get(ticker)
        value = None if price is None else dr._open_pnl(trade, price)
    out = []
    for d in held:
        if d == sold:
            now: float | None = trade["pnl_usd"]
        else:
            price = closes.get(d, {}).get(ticker)
            now = None if price is None else dr._open_pnl(trade, price)
        usd = None if now is None or value is None else now - value
        if now is not None:
            value = now
        orders = (d == filled) + (d == sold)
        out.append({"trade": trade["id"], "day": d, "usd": usd,
                    "fee_usd": fee * orders, "drag_usd": (drag or 0.0) * orders})
    return out


def _score_band(score) -> str:
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "none"
    return "80+" if value >= 80 else "70-79" if value >= 70 else "60-69" if value >= 60 else "<60"


def _band(value: float | None, edges: tuple[float, ...], names: tuple[str, ...]) -> str:
    return UNKNOWN if value is None else names[sum(value >= e for e in edges)]


def _conditions(outcome: dict) -> dict:
    """The market that day, the stock's gap and its volume at entry, as groups."""
    return {
        "market": _band(outcome.get("market_day_pct"), (-1, -.25, .25, 1),
                        ("down 1%+", "down", "flat", "up", "up 1%+")),
        "gap": _band(outcome.get("gap_pct"), (-2, 2, 5), ("down 2%+", "small", "up 2-5%", "up 5%+")),
        "volume": _band(outcome.get("rvol"), (1, 2), ("under 1x", "1-2x", "2x+")),
        **{k: outcome.get(k) for k in (*QUALITY, "best_r_max", "worst_r_max", "kept_pct",
                                       "stop_slip_usd", "gap_pct", "rvol", "market_day_pct")},
        "unmeasured": outcome.get("missing"),
    }


def _describe(trade: dict, row: dict) -> dict:
    """The columns a table can be split by."""
    filled = datetime.fromtimestamp(trade["filled_ts"], _ET)
    return {
        "kind": traders.CATEGORY_LABELS[row["category"]], "weekday": filled.strftime("%a"),
        "entry_time": f"{filled:%H}:{filled.minute // 30 * 30:02d}",
        "score_band": _score_band(trade.get("score")),
        "hold": "Overnight" if row["days_held"] else "Same day",
        "release": trade.get("release") or UNKNOWN,
        "reason": row["reason"] or ("still held" if not row["closed"] else UNKNOWN),
        "won": (row["pnl_usd"] > 0) if row["closed"] else None,
    }


def build(trades: Iterable[dict], start: date, end: date,
          closes: dict[date, dict[str, float]], outcomes: dict[str, dict] | None = None) -> Range:
    """``closes``: closing prices per day, from the last session before ``start`` on.
    ``outcomes``: ``tradequality`` results by trade id."""
    trades, days = list(trades), sessions(start, end)
    bounds = dr.day_bounds(start)[0], dr.day_bounds(end)[1]
    first = closes.get(dr.previous_session(start), {})
    final = closes.get(days[-1], {}) if days else {}
    rows, lines = [], []
    for trade in trades:
        row = dr._row(trade, *bounds, final.get(trade["ticker"]), first.get(trade["ticker"]))
        mine = _ledger(trade, start, end, days, closes)
        lines += mine
        known = [m["usd"] for m in mine if m["usd"] is not None]
        rows.append({**row, **_describe(trade, row),
                     **_conditions((outcomes or {}).get(trade["id"], {})),
                     "filled_ts": trade["filled_ts"], "init_stop": trade["init_stop"],
                     "closed_ts": trade["closed_ts"] if row["closed"] else None,
                     "range_usd": round(sum(known), 2) if known else None,
                     "unknown_days": len(mine) - len(known)})
    return Range(start, end, pd.DataFrame(rows),
                 pd.DataFrame(lines, columns=["trade", "day", "usd", "fee_usd", "drag_usd"]))


def load(start: date, end: date, *, user_id: str) -> Range:
    repo = dr._REPOSITORY
    bounds = dr.day_bounds(start)[0], dr.day_bounds(end)[1]
    return build(repo.positions(user_id, *bounds), start, end,
                 repo.closes(user_id, dr.previous_session(start), end),
                 _QUALITY.outcomes(user_id, bounds[0]))


def one(trade_id: str, *, user_id: str) -> dict | None:
    """One trade as it stands now: a line of ``Range.rows``; a held one at its last close."""
    repo = dr._REPOSITORY
    trade = repo.position(user_id, trade_id)
    if trade is None:
        return None
    start = _day(trade["filled_ts"])
    end = max(start, last_finished_session(),
              _day(trade["closed_ts"]) if trade["closed_ts"] is not None else start)
    closes = repo.closes(user_id, dr.previous_session(start), end)
    outcomes = _QUALITY.outcomes(user_id, trade["filled_ts"])
    return build([trade], start, end, closes, outcomes).rows.iloc[0].to_dict()


# ----------------------------------------------------------------------------- measuring
def likely_range(won: Iterable[bool], days: Iterable) -> tuple[int, int] | None:
    """95% range of a win rate, in whole percent. Results of one day share that day's market,
    so they count as fewer independent ones: Wilson's interval at the sample size the
    day-to-day spread leaves, with Student's t for the number of days. In simulation it holds
    the true rate 94% to 99% of the time from 5 days up; the plain interval drops to 72-85%
    once ideas of a day move together. None until there are two days."""
    from scipy.stats import t as student
    groups: dict = {}
    for win, day in zip(won, days):
        k, n = groups.get(day, (0, 0))
        groups[day] = k + bool(win), n + 1
    wins, n, g = sum(k for k, _ in groups.values()), sum(n for _, n in groups.values()), len(groups)
    if g < 2:
        return None
    p = wins / n
    if 0 < p < 1:
        spread = g / (g - 1) * sum((k - p * m) ** 2 for k, m in groups.values()) / n ** 2
        n = n / max(1.0, spread / (p * (1 - p) / n))
    else:                                   # no spread to measure: one result per day
        n = g
    z = float(student.ppf(.975, g - 1))
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round((mid - half) * 100), round((mid + half) * 100)


def worst_fall(daily: Iterable[float]) -> float:
    """The biggest drop of the running total from its high, in $ (0 or negative)."""
    total = high = worst = 0.0
    for usd in daily:
        total += usd
        high = max(high, total)
        worst = min(worst, total - high)
    return round(worst, 2)


def losing_streaks(won: Iterable[bool]) -> tuple[int, int]:
    """(longest, current) run of losing trades, oldest trade first."""
    longest = run = 0
    for w in won:
        run = 0 if w else run + 1
        longest = max(longest, run)
    return longest, run


def _quality(closed: pd.DataFrame) -> dict:
    """Averages of the measured trades; an unmeasured one is left out, not counted as 0."""
    means = {k: closed[k].dropna().astype(float).mean() for k in QUALITY}
    return {"measured": int(closed["best_r"].notna().sum()),
            "stop_slip_usd": round(float(closed["stop_slip_usd"].dropna().astype(float).sum()), 2),
            **{k: None if pd.isna(v) else round(float(v), 2) for k, v in means.items()}}


def measure(rows: pd.DataFrame, ledger: pd.DataFrame) -> dict:
    """Every number of one line of a table: a bot, a ticker, an hour, or everything."""
    if rows.empty:
        return {"range_usd": 0.0, "range_pct": 0.0, "account_usd": 0.0, "opened": 0, "closed": 0,
                "held": 0, "wins": 0, "losses": 0, "win_rate": None, "ideas": 0, "idea_win_rate": None, "win_low": None,
                "win_high": None, "avg_r": None, "avg_usd": None, "profit_factor": None,
                "net_usd": None, "net_pct": None, "invested_usd": 0.0,
                "net_fees_usd": 0.0, "net_drag_usd": 0.0, "drag_unknown": 0,
                "worst_fall_usd": 0.0, "fees_usd": 0.0, "drag_usd": 0.0, "gross_usd": 0.0,
                "fee_share": None,
                "longest_losing": 0, "losing_now": 0,
                "days": 0, "early": True, "unknown": 0, "measured": 0, "stop_slip_usd": 0.0,
                **dict.fromkeys(QUALITY)}
    closed = rows[rows["closed"].notna()].sort_values("closed")
    won = closed["pnl_usd"] > 0
    by_idea = closed.groupby("idea")
    ideas = by_idea["pnl_usd"].sum() > 0
    low_high = likely_range(ideas, by_idea["opened"].min().str[:10])
    usd = ledger["usd"].astype(float)
    daily = usd.groupby(ledger["day"]).sum()
    account = dr.ACCOUNT_USD * rows["bot"].nunique()
    gain, loss = closed.loc[won, "pnl_usd"].sum(), -closed.loc[~won, "pnl_usd"].sum()
    r = closed["r"].dropna().astype(float)
    longest, current = losing_streaks(won)
    days = closed["closed"].str[:10].nunique()
    total = round(float(usd.sum()), 2)
    fees = round(float(ledger["fee_usd"].sum()), 2)
    drag = round(float(ledger["drag_usd"].sum()), 2)
    gross = round(total + fees + drag, 2)   # the same lines, before their costs
    net, invested = float(closed["pnl_usd"].sum()), float(closed["stake"].sum())
    return {
        # the closed trades alone: profit after all costs, out of the money put into them
        "net_usd": round(net, 2) if len(closed) else None, "invested_usd": round(invested, 2),
        "net_pct": round(net / invested * 100, 2) if invested else None,
        "net_fees_usd": round(float(closed["fee_usd"].sum()), 2),
        "net_drag_usd": round(float(closed["drag_usd"].dropna().astype(float).sum()), 2),
        "drag_unknown": int(closed["drag_usd"].isna().sum()),
        "range_usd": total, "range_pct": round(total / account * 100, 2), "account_usd": account,
        "opened": int((~rows["carried"].astype(bool)).sum()), "closed": len(closed),
        "held": len(rows) - len(closed), "wins": int(won.sum()), "losses": int((~won).sum()),
        # Two populations: ``win_rate`` is out of closed trades; the idea rate and its range
        # are out of ideas, one vote each.
        "win_rate": round(won.mean() * 100) if len(closed) else None,
        "idea_win_rate": round(ideas.mean() * 100) if len(ideas) else None,
        "ideas": len(ideas), "win_low": low_high and low_high[0],
        "win_high": low_high and low_high[1],
        "avg_r": round(float(r.mean()), 2) if len(r) else None,
        "avg_usd": round(float(closed["pnl_usd"].mean()), 2) if len(closed) else None,
        "profit_factor": round(gain / loss, 2) if loss > 0 else None,
        "worst_fall_usd": worst_fall(daily), "fees_usd": fees, "drag_usd": drag,
        "gross_usd": gross,
        "fee_share": round(fees / gross * 100) if gross > 0 else None,
        "longest_losing": longest, "losing_now": current,
        **_quality(closed),
        "days": days, "early": days < MIN_DAYS, "unknown": int((rows["unknown_days"] > 0).sum()),
    }


def _sorted(dimension: str, values: Iterable) -> list:
    order = _ORDER.get(dimension)
    return sorted(values, key=(lambda v: order.index(v)) if order else str)


def split(rng: Range, dimension: str) -> dict[str, dict]:
    """``measure`` for every value of a column of ``rows``."""
    if rng.rows.empty:
        return {}
    keys = rng.rows.set_index("id")[dimension]
    lines = dict(tuple(rng.ledger.groupby(rng.ledger["trade"].map(keys))))
    groups = dict(tuple(rng.rows.groupby(dimension)))
    return {name: measure(groups[name], lines.get(name, rng.ledger.iloc[:0]))
            for name in _sorted(dimension, groups)}


def grid(rng: Range, down: str, across: str, value: str) -> pd.DataFrame:
    """One measure for every pair of two columns; empty where nothing traded."""
    if rng.rows.empty:
        return pd.DataFrame()
    cells = {}
    for name, rows in rng.rows.groupby(across):
        part = Range(rng.start, rng.end, rows, rng.ledger[rng.ledger["trade"].isin(rows["id"])])
        cells[name] = {k: m[value] for k, m in split(part, down).items()}
    out = pd.DataFrame(cells, dtype=float)
    return out.reindex(index=_sorted(down, out.index), columns=_sorted(across, out.columns))


def daily(rng: Range) -> list[dict]:
    """One line per trading day of the range (and per other day with a trade)."""
    book = rng.rows.set_index("id") if not rng.rows.empty else None
    account = dr.ACCOUNT_USD * (rng.rows["bot"].nunique() if book is not None else 1)
    by_day = dict(tuple(rng.ledger.groupby("day")))
    out, total = [], 0.0
    for day in sorted({*sessions(rng.start, rng.end), *by_day}):
        lines = by_day.get(day)
        line = {"day": day, "usd": 0.0, "pct": 0.0, "closed": 0, "wins": 0, "opened": 0,
                "best": None, "worst": None, "unknown": 0}
        if lines is not None:
            mine = book.loc[lines["trade"]]
            ds = day.isoformat()
            closed = mine[mine["closed"].str.startswith(ds).fillna(False).astype(bool)]
            usd = lines["usd"].astype(float)
            total += float(usd.sum())
            per_bot = usd.groupby(mine["bot"].to_numpy()).sum()
            line |= {
                "usd": round(float(usd.sum()), 2), "closed": len(closed),
                "wins": int((closed["pnl_usd"] > 0).sum()),
                "opened": int(mine["opened"].str.startswith(ds).sum()),
                "best": per_bot.idxmax() if per_bot.max() > 0 else None,
                "worst": per_bot.idxmin() if per_bot.min() < 0 else None,
                "unknown": int(usd.isna().sum()),
            }
            line["pct"] = round(line["usd"] / account * 100, 2)
        out.append({**line, "total_usd": round(total, 2)})
    return out


def periods(days: list[dict], by: str) -> list[dict]:
    """Weekly (``by="week"``, its Monday) or monthly lines out of ``daily``."""
    groups: dict[str, list[dict]] = {}
    for d in days:
        monday = d["day"] - timedelta(days=d["day"].weekday())
        groups.setdefault(monday.isoformat() if by == "week" else d["day"].strftime("%Y-%m"),
                          []).append(d)
    return [{by: name, "usd": round(sum(d["usd"] for d in ds), 2),
             "pct": round(sum(d["pct"] for d in ds), 2),
             "closed": sum(d["closed"] for d in ds), "wins": sum(d["wins"] for d in ds),
             "green": sum(d["usd"] > 0 for d in ds), "red": sum(d["usd"] < 0 for d in ds)}
            for name, ds in groups.items()]


def mismatch(rng: Range) -> float:
    """How far the days are from realized + change in open P&L, in $ (0 when all is well).
    Positions with an unknown day are left out: they have no complete result to compare."""
    if rng.rows.empty:
        return 0.0
    whole = rng.rows[(rng.rows["unknown_days"] == 0) & rng.rows["day_usd"].notna()]
    parts = rng.ledger[rng.ledger["trade"].isin(whole["id"])]
    return round(abs(float(parts["usd"].astype(float).sum()) - float(whole["day_usd"].sum())), 2)


# ----------------------------------------------------------------------------- the rest
def portfolio_range(account: dict, start: date, end: date) -> dict | None:
    """A long-term portfolio bot over the range; None when it had not started."""
    state = account["state"]
    value = {row["day"]: row["equity"] for row in state.get("equity", [])}
    inside = [d for d in sorted(value) if start.isoformat() <= d <= end.isoformat()]
    before = [d for d in sorted(value) if d < start.isoformat()]
    if not inside:
        return None
    cash = state["start_cash"]
    usd = value[inside[-1]] - (value[before[-1]] if before else cash)
    closed = [t for d in inside if (p := dr.portfolio_day(account, date.fromisoformat(d)))
              for t in p["closed"]]
    return {"bot": account["name"], "usd": round(usd, 2), "pct": round(usd / cash * 100, 2),
            "account_usd": round(value[inside[-1]], 2), "prices_of": inside[-1], "closed": closed,
            "wins": sum(t["pnl_usd"] > 0 for t in closed)}


def portfolios(start: date, end: date) -> list[dict]:
    rows = (portfolio_range(a, start, end) for a in portfoliobots.accounts())
    return [r for r in rows if r is not None]


def attention(rng: Range) -> list[str]:
    """Things worth a look, in plain words. Evidence, not advice to switch a bot off."""
    out = []
    for bot, m in split(rng, "bot").items():
        if m["losing_now"] >= STREAK:
            out.append(f"{bot}: the last {m['losing_now']} closed trades all lost.")
    unknown = 0 if rng.rows.empty else int((rng.rows["unknown_days"] > 0).sum())
    if unknown:
        out.append(f"{unknown} position(s) have a day without a closing price, so that part of "
                   "their result is missing.")
    if (gap := mismatch(rng)) > 0.05 + 0.01 * len(rng.rows):
        out.append(f"The days do not add up to the trades by ${gap:,.2f}: please report this.")
    return out

