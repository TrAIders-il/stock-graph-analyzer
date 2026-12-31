#!/usr/bin/env python
"""Would the broker router accept what the replay's shared account accepts?

    python scripts/algo_replay_ab.py --base <ref> --mode etf --all-days --rows rows.json
    python scripts/account_check.py rows.json --report out.md

Two programs decide which orders one cash account may hold: ``algo_economics.allocate`` in the
replay and ``brokers.router.Router`` at the broker. This runs the same replayed orders, in the
order they happened, through the real router against the in-memory broker, and compares every
order: taken or not, the reason, the shares, settled and unsettled cash before it, and the
cents it made. Then it repeats the router alone under smaller order caps and loss budgets.

Both programs share ``costs``, ``etf_links`` and ``schedule``, so a fault in those would show on
neither side. ``by_hand`` is a third account that imports none of them: it has the tariff, the
exposure rule and the bank holidays written out, in decimals. Each program must match it too.
It is worked out on each program's own prices: the broker's are whole cents, and the paper
account takes the modeled drag out of its cash. The two programs can therefore decide alike and
still earn different dollars. The report gives that gap and how much of it whole-cent prices explain.

The holidays are written down for the days in ``SETTLEMENT_KNOWN`` only. Rows outside them end in
HOLD: nothing is compared, because two programs on one calendar prove nothing about it.
Exit code: 0 agree, 1 differ, 3 HOLD.

``--evidence FILE`` writes what ``algo_gate.py`` asks for before it calls anything an improvement:
both sides of the comparison, base and change, held against ``by_hand``, and every replayed trade
priced again by ``worth``, because the statistics are made of those dollars. The file names the
code, the bars and the exact rows it was made from (``algo_evidence.read_account``).

It answers which orders are *possible*, not whether they are any good. **It shows nothing about
fills**: entry and exit prices and times are the replay's, handed to the simulated broker, and an
order that a five-minute bar reached may still have been missed live. Every order fills at once,
so cash reserved for a waiting order is never seen here. There is no broker, no network and no
stored account: the book is a throwaway SQLite file.

The virtual book books a trade whether or not the broker took it, so a refused bot does not get
a second signal that day. The shared account is therefore compared without later signals.

``--room BOT`` counts how many of an early double-bottom bot's entries leave enough space to the
neckline to pay the costs. It reads no result of any trade.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import sys
import tempfile
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import pandas as pd  # noqa: E402

import algo_economics as economics  # noqa: E402
import algo_evidence as proof  # noqa: E402
import algo_replay_ab as ab  # noqa: E402
from stockanalyzer import costs, etf_links  # noqa: E402
from stockanalyzer.brokers.base import round_price  # noqa: E402
from stockanalyzer.brokers.config import RouterSettings  # noqa: E402
from stockanalyzer.brokers.router import Router, entry_id  # noqa: E402
from stockanalyzer.brokers.sim import SimBroker  # noqa: E402

UNLIMITED = 1e12
# (order cap $, daily loss budget $). The first is the router's default.
LIMITS = ((300, 30), (500, 30), (500, 50), (1000, 30), (1000, 50), (1000, 100))
# What an account can answer. A sample in which one never came up says nothing about that rule.
ANSWERS = ("taken", "no whole share", "not worth the fee", "holds this ticker", "holds the same stock",
           "cash not settled yet", "no cash left")
# The replay's account drops these orders before it looks at its cash, so it can't say what it held.
BY_SIZE = ("no whole share", "not worth the fee")
NOT_ASKED = "not asked"
CENT = .01


def orders(rows, strategies) -> list[dict]:
    """The first signals of the live bots whose replay reads finished bars, in the order the
    shared account sees them."""
    sure = [s for s in strategies if not s.startswith(economics.FORMING_BAR_BOTS)]
    out = []
    for row in rows:
        for t in row["trades"]:
            if t["trader"] in sure and not t.get("later"):
                out.append({**t, "id": f"{row['day']}-{row['ticker']}-{t['trader']}", "ticker": row["ticker"],
                            "day": row["day"], "rank": sure.index(t["trader"]),
                            "in_ts": ab._epoch(row["day"], t["in"]),
                            "out_ts": ab._epoch(row["day"], t["out"] or t["held_until"])})
    return sorted(out, key=lambda t: (t["in_ts"], economics.priority(t)))


def marks(frames: dict[str, pd.DataFrame]):
    """``price(ticker, ts)``: the close of the last five-minute bar finished by ``ts``."""
    series = {}
    for ticker, bars in frames.items():
        index = pd.DatetimeIndex(bars.index)
        index = index.tz_localize("America/New_York") if index.tz is None else index
        ends = (index - pd.Timestamp(0, tz="UTC")).total_seconds().to_numpy() + economics.BAR_S
        series[ticker] = ends, bars["close"].to_numpy(dtype=float)

    def price(ticker, ts):
        ends, close = series[ticker]
        k = int(ends.searchsorted(ts, side="right")) - 1
        return float(close[k]) if k >= 0 else None
    return price


def route(todo, links, frames, cash=10_000.0, cap=UNLIMITED, budget=UNLIMITED) -> dict:
    """Run ``todo`` through the real router. ``{taken: {id: net $}, refused: {id: why}, orders:
    {id: record}}``, a record as in ``by_hand``."""
    from stockanalyzer.brokers.ledger import unsettled
    from stockanalyzer.db import sandbox
    from stockanalyzer.db.repositories.etf_links import EtfLinkRepository
    now = [0.0]
    broker = SimBroker(cash=cash, clock=lambda: now[0])
    price, taken, refused, unsold, records = marks(frames), {}, {}, [], {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        book = Path(tmp) / "links.db"
        with sandbox.sandbox_book(book) as owner:
            for link in links:
                EtfLinkRepository().upsert(owner, link.etf, link.underlying, link.leverage, link.source)
            router = Router(broker, RouterSettings(
                enabled=True, traders=frozenset(t["trader"] for t in todo), max_order_usd=cap,
                daily_loss_limit_usd=budget), clock=lambda: now[0], user_id=owner)
            # Nobody knows what came first inside a bar, so an exit counts at the bar's end,
            # as in the shared account. At one moment exits go before entries.
            events = sorted([(t["out_ts"] + economics.BAR_S, 0, n, t) for n, t in enumerate(todo)]
                            + [(t["in_ts"], 1, n, t) for n, t in enumerate(todo)], key=lambda e: e[:3])
            for ts, entering, _, t in events:
                now[0] = ts
                plan = {k: t[k] for k in ("id", "ticker", "trader", "entry", "stop", "target")}
                if entering:
                    for pos in broker.positions():
                        broker.set_price(pos.symbol, price(pos.symbol, ts))
                    if t["ticker"] not in {p.symbol for p in broker.positions()}:
                        broker.set_price(t["ticker"], round_price(t["entry"]))
                    waiting = unsettled(broker.fills(0), ts)
                    cash_now = broker.account().cash
                    out = router.on_open({**plan, "status": "open", "stake": t["stake"]})
                    why, qty = "", None
                    if out.action == "placed":
                        taken[t["id"]], qty = None, out.orders[0].qty
                    else:
                        refused[t["id"]], why = out.reason, reason(out.reason)
                        if why == "cash":           # "needs 1002.50, settled cash 97.50"
                            why = _short_of(float(out.reason.split()[1].rstrip(",")), cash_now)
                    records[t["id"]] = {"why": why, "qty": qty, "settled": cash_now - waiting,
                                        "unsettled": waiting, "net": None}
                elif t["id"] in taken:
                    broker.set_price(t["ticker"], t["raw_exit"])
                    if router.on_close(plan).action != "closed":
                        unsold.append(t["id"])
        sandbox.release(book)
    if unsold or broker.positions():
        raise RuntimeError(f"not sold in the simulation: {unsold}")
    fills = broker.fills(0)
    for tid in taken:
        mine = [f for f in fills if f.client_order_id.startswith(entry_id(tid))]
        (buy,) = [f for f in mine if f.side == "buy"]
        cashflow = sum((1 if f.side == "sell" else -1) * f.qty * f.price - f.commission for f in mine)
        taken[tid] = records[tid]["net"] = cashflow - buy.qty * costs.round_trip_cost(buy.price)
    return {"taken": taken, "refused": refused, "orders": records}


def allocated(todo, links, cash=10_000.0) -> dict:
    """The same orders in the replay's shared account, answered like ``route``. An order it
    drops for its size never meets the cash, which is then ``NOT_ASKED``."""
    from stockanalyzer.data.schedule import settles
    sized = {t["id"]: economics.whole_shares(t, costs) for t in todo}
    small = {t["id"]: "too small" if t["stake"] >= t["entry"] else "buys no whole share"
             for t in todo if sized[t["id"]] is None}
    orders_, trace = [t for t in sized.values() if t], []
    economics.allocate(orders_, links, cash, etf_links.related_held, settles, trace)
    records = {tid: {"why": reason(why), "qty": None, "settled": NOT_ASKED, "unsettled": NOT_ASKED, "net": None}
               for tid, why in small.items()}
    for t, settled, waiting in trace:
        why = reason(t["refused"])
        if why == "cash":
            why = _short_of(t["stake"] + t["fee_usd"] / 2, settled + waiting)
        records[t["id"]] = {"why": why, "qty": None if why else t["shares"], "settled": settled,
                            "unsettled": waiting, "net": None if why else t["net_usd"]}
    return {"taken": {t["id"]: t["net_usd"] for t in orders_ if not t["refused"]},
            "refused": {**{t["id"]: t["refused"] for t in orders_ if t["refused"]}, **small},
            "orders": records}


def _short_of(cost: float, money: float) -> str:
    return "cash not settled yet" if money >= cost - 1e-6 else "no cash left"


# --------------------------------------------------------------------------- #
# The account worked out by hand. It imports no rule of the app, on purpose.
# --------------------------------------------------------------------------- #
# Weekdays on which the exchange or the banks are closed: no sale settles on them. To audit or
# extend them, use nyse.com/markets/hours-calendars and the Federal Reserve Banks' holiday schedule
# (frbservices.org), never the app's own calendar. Extend both constants together.
SETTLEMENT_KNOWN = ("2026-10-01", "2027-12-23")         # first and last day a sale may be made on
NO_SETTLEMENT = frozenset("""
    2026-10-12 2026-11-11 2026-11-26 2026-12-25
    2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06
    2027-10-11 2027-11-11 2027-11-25 2027-12-24""".split())


def money_day(day: str) -> str:
    """The day on which the money of a sale on ``day`` buys again."""
    if not SETTLEMENT_KNOWN[0] <= day <= SETTLEMENT_KNOWN[1]:
        raise ValueError(f"no holidays written down around {day}")
    d = date.fromisoformat(day) + timedelta(days=1)
    while d.weekday() > 4 or d.isoformat() in NO_SETTLEMENT:
        d += timedelta(days=1)
    return d.isoformat()


def dec(x) -> Decimal:
    return Decimal(repr(float(x)))


def worth(t) -> float:
    """What a replayed trade leaves at the bot's own stake, fractions of a share included."""
    qty, entry = dec(t["shares"]), dec(t["entry"])
    order = max(Decimal("2.50"), round(qty, 6).to_integral_value(ROUND_CEILING) * Decimal("0.01"))
    return float(qty * (dec(t["raw_exit"]) - entry - max(Decimal("0.02"), entry / 1000)) - 2 * order)


def mispriced(rows) -> list[str]:
    """The trades whose dollars, as the statistics use them, are not ``worth``."""
    return [f"{row['day']} {row['ticker']} {t['trader']}: {t['net_usd']:+.2f} $, by hand {worth(t):+.2f} $"
            for row in rows for t in row["trades"] if "net_usd" in t and not abs(t["net_usd"] - worth(t)) < CENT]


def by_hand(todo, links, cash=10_000.0, broker=False) -> dict[str, dict]:
    """``{id: {why ("" = taken), qty, settled, unsettled, net}}``, the cash as it was before the
    order. ``broker``: whole-cent prices and real cash. Otherwise the paper account's."""
    def price(x):
        return dec(x).quantize(Decimal("0.01" if x >= 1 else "0.0001"), ROUND_HALF_EVEN) if broker else dec(x)
    stock = {link.etf: link.underlying for link in links}
    settled, waiting, held, out = dec(cash), [], [], {}
    for t in todo:                                              # in the order they happened
        for h in [h for h in held if h["until"] <= t["in_ts"]]:
            held.remove(h)
            waiting.append((money_day(h["day"]), h["back"]))
        settled += sum((usd for day, usd in waiting if day <= t["day"]), Decimal(0))
        waiting = [(day, usd) for day, usd in waiting if day > t["day"]]
        coming = sum((usd for _, usd in waiting), Decimal(0))
        entry, stop, target = (price(t[k]) for k in ("entry", "stop", "target"))
        qty = int(dec(t["stake"]) / entry)
        fee = max(Decimal("2.50"), qty * Decimal("0.01"))       # one order; a trade is two
        drag = qty * max(Decimal("0.02"), entry / 1000)
        cost, own = qty * entry + fee, stock.get(t["ticker"], t["ticker"])
        if qty < 1:
            why = "no whole share"
        elif not 0 < stop < entry < target or qty * (target - entry) - 2 * fee - drag < 4 * fee:
            why = "not worth the fee"                           # keeps under twice the round trip
        elif any(h["ticker"] == t["ticker"] for h in held):
            why = "holds this ticker"
        elif any(stock.get(h["ticker"], h["ticker"]) == own for h in held):
            why = "holds the same stock"
        elif settled < cost:
            why = "cash not settled yet" if settled + coming >= cost else "no cash left"
        else:
            why = ""
        out[t["id"]] = {"why": why, "qty": None if why else qty, "settled": float(settled),
                        "unsettled": float(coming), "net": None}
        if not why:
            sale = qty * dec(t["raw_exit"]) - fee
            out[t["id"]]["net"] = float(sale - cost - drag)
            settled -= cost
            held.append({"ticker": t["ticker"], "until": t["out_ts"] + 300, "day": t["day"],
                         "back": sale - (0 if broker else drag)})
    return out


def disagreements(todo, router: dict, shared: dict, links, cash=10_000.0) -> dict[str, list[str]]:
    """{order id: what differs}: router against shared account, and each against ``by_hand``. A
    value one side doesn't have is missing evidence and counts as a difference."""
    def said(x, field):
        value = (x["why"] or "taken") if field == "why" and x["why"] is not None else x[field]
        return "missing" if value is None else f"{value:.2f}" if isinstance(value, float) else value

    def apart(x, y, field):
        a, b = x[field], y[field]
        if a == NOT_ASKED:
            return x["why"] not in BY_SIZE or y["why"] not in BY_SIZE
        if a is None or b is None:
            return a is not b
        return not abs(a - b) < CENT                        # also true for a value that is no number
    nothing = dict.fromkeys(("why", "qty", "settled", "unsettled", "net"))
    sides = {"router": (router, by_hand(todo, links, cash, broker=True)),
             "shared account": (shared, by_hand(todo, links, cash))}
    out = {}
    for tid in (t["id"] for t in todo):
        lines, wrong = [], []
        a, b = router.get(tid, nothing), shared.get(tid, nothing)
        for field in ("why", "qty"):
            if a[field] != b[field]:
                lines.append(f"{field}: router {said(a, field)}, shared account {said(b, field)}")
        for name, (found, truth) in sides.items():
            x, y = found.get(tid, nothing), truth[tid]
            wrong += [f"{name} {field}: {said(x, field)}, by hand {said(y, field)}"
                      for field in ("why", "qty", "settled", "unsettled", "net")
                      if (x[field] != y[field] if field in ("why", "qty") else apart(x, y, field))]
        if lines and not wrong:
            lines.append("each is right on its own prices, the broker's are whole cents")
        if lines or wrong:
            out[tid] = lines + wrong
    return out


def dollar_gap(todo, router: dict, shared: dict, links, cash=10_000.0) -> dict:
    """Router minus shared account in dollars. ``rounding`` is the same gap between the two accounts
    worked out by hand, which differ in nothing but whole-cent order prices. What is left is
    ``unexplained``. ``orders``: how many earned a different amount in each program."""
    def net(records):
        return sum(x["net"] or 0.0 for x in records.values())
    gap = net(router) - net(shared)
    rounding = net(by_hand(todo, links, cash, broker=True)) - net(by_hand(todo, links, cash))
    return {"total": gap, "rounding": rounding, "unexplained": gap - rounding,
            "orders": sum(abs((router[k]["net"] or 0.0) - (shared[k]["net"] or 0.0)) >= CENT / 2
                          for k in router.keys() & shared.keys())}


def outside(todo) -> str:
    """Why these orders can't be checked at all, or ""."""
    first, last = SETTLEMENT_KNOWN
    days = sorted({t["day"] for t in todo if not first <= t["day"] <= last})
    if not days:
        return ""
    return (f"Settlement days are written down for sales from {first} to {last}. "
            f"{sum(t['day'] in days for t in todo)} of {len(todo)} orders are outside, first on {days[0]}. Nothing was "
            "compared, so no agreement is claimed. Add the holidays (NO_SETTLEMENT) or leave those days out")


def reason(text: str) -> str:
    """A refusal without its numbers."""
    for word, short in (("not worth", "not worth the fee"), ("too small", "not worth the fee"),
                        ("buys no whole", "no whole share"), ("existing symbol", "holds this ticker"),
                        ("already holds", "holds this ticker"), ("underlying", "holds the same stock"),
                        ("overlap", "holds the same stock"), ("opposite", "holds the same stock"),
                        ("daily loss", "daily loss budget"), ("settled", "cash"), ("no cash", "cash")):
        if word in text:
            return short
    return text


def room(rows, frames, bot: str) -> dict:
    """For each entry of an early double-bottom bot: does the nearer of its target and the
    neckline pay the current cost rule, at the bot's stake and at the router's default cap?"""
    from stockanalyzer.setups import double_bottom as setup
    from stockanalyzer.setups.base import hhmm
    (cfg,) = [v for v in setup.VARIANTS if v.name == bot and v.early]
    out, dates = Counter(), {"entries": set(), "skipped": set()}
    for row in rows:
        for t in row["trades"]:
            if t["trader"] != bot or t.get("later"):
                continue
            bars = frames[row["ticker"]]
            index = pd.DatetimeIndex(bars.index)
            local = index.tz_convert("America/New_York") if index.tz is not None else index
            clock = local.strftime("%H:%M")
            s = bars[(local.strftime("%Y-%m-%d") == row["day"]) & (clock >= "09:30") & (clock < t["in"])]
            hit = setup.find_bottoms(s["high"].to_numpy(float), s["low"].to_numpy(float), hhmm(s.index), cfg)
            opening = bars[(local.strftime("%Y-%m-%d") == row["day"]) & (clock == t["in"])]["open"]
            if hit is None or len(opening) != 1:
                raise RuntimeError(f"cannot rebuild {row['day']} {row['ticker']}")
            neck, entry = float(hit[2]), t["entry"]
            out["entries"] += 1
            out["filled below the bar's open"] += entry < round(float(opening.iloc[0]), 4)
            out["neckline nearer than the target"] += neck < t["target"]
            out["already at or above the neckline when filled"] += entry >= neck
            ceiling = min(neck, t["target"])
            for name, stake in (("bot stake", t["stake"]), ("$300 cap", 300.0)):
                qty = int(stake / entry + 1e-9)
                pays = [bool(qty and limit > entry
                             and costs.entry_check(entry, t["stop"], limit, qty * entry).ok)
                        for limit in (t["target"], ceiling)]
                out[f"{name}, target pays"] += pays[0]
                out[f"{name}, nearer of target and neckline pays"] += pays[1]
                if name == "bot stake" and pays[0]:
                    dates["entries"].add(row["day"])
                    if not pays[1]:
                        dates["skipped"].add(row["day"])
    out["sessions in the sample"] = len({row["day"] for row in rows})
    out["dates with an entry at bot stake"] = len(dates["entries"])
    out["dates a neckline rule would change"] = len(dates["skipped"])
    return dict(out)


def compared(data: dict, frames: dict, side: str = "change"):
    """(orders, links, cash, router, shared account, what differs) of one side of the replay."""
    m = data["manifest"]
    links = [etf_links.EtfLink(**x["link"]) for x in m["links"].values() if x["link"]]
    todo, cash = orders(data[side], m["strategies"][side]), m["account"]["cash"]
    if outside(todo):
        return todo, links, cash, None, None, None
    empty = {"taken": {}, "refused": {}, "orders": {}}
    router = route(todo, links, frames, cash) if todo else empty
    shared = allocated(todo, links, cash) if todo else empty
    return todo, links, cash, router, shared, disagreements(todo, router["orders"], shared["orders"], links, cash)


def evidence(data: dict, frames: dict, source: bytes) -> dict:
    """What the gate reads (``algo_evidence.read_account``). ``source``: the rows file itself."""
    sides = {}
    for side in ("base", "change"):
        todo, links, cash, router, shared, differ = compared(data, frames, side)
        x = sides[side] = {"orders": len(todo), "hold": outside(todo), "mispriced": mispriced(data[side])}
        if not x["hold"]:
            x.update(differ=differ, gap=dollar_gap(todo, router["orders"], shared["orders"], links, cash),
                     taken=len(router["taken"]), router_usd=sum(router["taken"].values()),
                     shared_usd=sum(shared["taken"].values()), by_bot=dict(Counter(t["trader"] for t in todo)))
    m = data["manifest"]
    return {"version": proof.ACCOUNT_VERSION, "code": proof.code_id(ROOT, proof.ACCOUNT_TOOLS),
            "rows": hashlib.sha256(source).hexdigest(), "manifest": ab.manifest_id(m), "data": m["data"],
            "sides": sides}


def check(data: dict, frames: dict, room_bot: str | None = None) -> dict:
    todo, links, cash, *same, differ = compared(data, frames)
    if hold := outside(todo):
        return {"orders": len(todo), "hold": hold}
    router, shared = same
    seen = Counter(x["why"] or "taken" for x in shared["orders"].values())
    limits = {}
    for cap, budget in LIMITS:
        got = route(todo, links, frames, cash, cap, budget)
        limits[f"{cap}/{budget}"] = {
            "taken": len(got["taken"]), "net_usd": sum(got["taken"].values()),
            "days": len({k[:10] for k in got["taken"]}),
            "by_bot": dict(Counter(k.split("-", 4)[4] for k in got["taken"])),
            "refused": dict(Counter(map(reason, got["refused"].values())))}
    return {"orders": len(todo), "hold": "", "gap": dollar_gap(todo, router["orders"], shared["orders"], links, cash),
            "not_asked": sum(x["settled"] == NOT_ASKED for x in shared["orders"].values()),
            "router": len(router["taken"]), "shared": len(shared["taken"]),
            "router_usd": sum(router["taken"].values()), "shared_usd": sum(shared["taken"].values()),
            "refused": [dict(Counter(map(reason, x["refused"].values()))) for x in same], "differ": differ,
            "fills": "injected from the replay, entries and exits",
            "never_tried": [x for x in ANSWERS if not seen[x]],
            "limits": limits, "room": room(data["change"], frames, room_bot) if room_bot else None}


def _usd(x: float) -> str:
    return f"{round(x, 2) + 0.0:+.2f} $"                    # + 0.0: never "-0.00"


def render(r: dict) -> str:
    if r["hold"]:
        return f"# Shared account against the broker router\n\n**HOLD.** {r['hold']}.\n"
    out = ["# Shared account against the broker router", "",
           f"{r['orders']} first signals of finished-bar bots, no order cap and no loss budget.", "",
           "**No evidence about fills.** Entry and exit prices and times were handed to the simulated broker "
           "from the replay. Only the account's decisions and arithmetic are compared.", "",
           "| Program | Taken | Net $ | Refused |", "|---|---:|---:|---|"]
    for name, taken, usd, why in (("Broker router", r["router"], r["router_usd"], r["refused"][0]),
                                  ("Shared account", r["shared"], r["shared_usd"], r["refused"][1])):
        out.append(f"| {name} | {taken} | {usd:+.2f} | {_counts(why)} |")
    out += ["", f"{len(r['differ'])} orders are decided differently by the two programs (answer, reason, shares), or one "
            "of the programs departs from the account worked out by hand on its own prices (also cash and net)."]
    out += [f"- {tid}: {'; '.join(lines)}" for tid, lines in r["differ"].items()]
    gap = r["gap"]
    out += ["", "The two programs earn the same on every order." if not gap["orders"] and abs(gap["total"]) < CENT / 2 else
            f"**The dollars are not equal:** router minus shared account {_usd(gap['total'])}, from {gap['orders']} orders. "
            f"Whole-cent order prices at the broker explain {_usd(gap['rounding'])} of it, worked out by hand. "
            f"Unexplained: {_usd(gap['unexplained'])}."]
    if r["not_asked"]:
        out += ["", f"The shared account's cash is unknown before {r['not_asked']} orders, which it dropped for their size "
                "without looking at it."]
    if r["never_tried"]:
        out += ["", f"Never came up here, so not checked by this sample: {', '.join(r['never_tried'])}."]
    out += ["", "## The router under real limits", "",
            "Possible orders only. The dollars describe a known sample and choose no limit.", "",
            "| Order cap / daily loss budget | Taken | Days | Net $ | Refused | Taken per bot |",
            "|---|---:|---:|---:|---|---|"]
    for name, x in r["limits"].items():
        cap, budget = name.split("/")
        out.append(f"| ${cap} / ${budget} | {x['taken']} | {x['days']} | {x['net_usd']:+.2f} | "
                   f"{_counts(x['refused'])} | {_counts(x['by_bot'])} |")
    if r["room"]:
        out += ["", "## Room to the neckline", "", "No result of any trade was read.", "",
                *[f"- {k}: {v}" for k, v in r["room"].items()]]
    return "\n".join(out) + "\n"


def _counts(found: dict) -> str:
    return ", ".join(f"{k} {n}" for k, n in sorted(found.items(), key=lambda x: (-x[1], x[0]))) or "none"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rows", help="file written by algo_replay_ab.py --rows")
    ap.add_argument("--room", metavar="BOT", help="an early double-bottom bot, e.g. xfade-early-1r")
    ap.add_argument("--report")
    ap.add_argument("--json", dest="json_out")
    ap.add_argument("--evidence", help="write the file algo_gate.py reads, for both sides, and no limits table")
    a = ap.parse_args(argv)
    source = Path(a.rows).read_bytes()
    data = json.loads(source)
    # Pickles run code when read: only the folder algo_replay_ab.py wrote itself, unchanged since.
    frames = {t: pickle.loads(ab.frozen_bars(Path(data["hist"]), t, data["manifest"]))["i5"]
              for t in data["manifest"]["universe"]}
    if a.evidence:
        sides = proof.seal(a.evidence, evidence(data, frames, source))["sides"]
        for side, x in sides.items():
            print(f"{side}: {x['orders']} orders. " + (f"HOLD. {x['hold']}" if x["hold"] else
                  f"{len(x['differ'])} differ, {len(x['mispriced'])} trades mispriced, "
                  f"unexplained {_usd(x['gap']['unexplained'])}"))
        if any(x["hold"] for x in sides.values()):
            return 3
        return int(any(x["differ"] or x["mispriced"] or not abs(x["gap"]["unexplained"]) < CENT for x in sides.values()))
    result = check(data, frames, a.room)
    sys.stdout.reconfigure(encoding="utf-8")
    print(render(result))
    if a.report:
        Path(a.report).write_text(render(result), encoding="utf-8")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    if result["hold"]:
        return 3
    return 1 if result["differ"] or abs(result["gap"]["unexplained"]) >= CENT else 0


if __name__ == "__main__":
    raise SystemExit(main())
