"""Trading costs: the entry gate every bot obeys, and one cost basis for reports.

The entry gate uses Interactive Israel USD commission per order and modeled execution drag.
The virtual book uses fractional quantities. The router checks whole shares separately.

**The result of a trade** (``booked_pnl``, ``open_pnl``) is one contract, used by the book,
the reports, the exports, the replay and the gate (``docs/accounting.md``):

    net = gross - commission - execution drag

Gross is the move between the raw fills. Commission is the broker fee. Drag is the modeled
spread and slippage (``round_trip_cost``); it is charged beside the fill, never inside it, so
it counts once. ``PnL.basis`` says what a net was charged: see the constants below.

"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

PER_SHARE = 0.02          # flat round-trip $/share (the book's _SPREAD_PER_SHARE)
BPS = 10.0                # round-trip floor in basis points of price
ORDER_FEE = 2.5           # minimum USD commission per order
ACCOUNT_FEE = 2 * ORDER_FEE        # minimum round trip
ACCOUNT_STAKES = (300.0, 500.0, 1000.0)
STAKE_USD = 1000.0        # the book's default stake per trade
MIN_NET_TO_FEE = 2.0      # profit at target, after the fee, must be >= this x the fee


@dataclass(frozen=True)
class EntryCheck:
    """What a trade is worth in dollars once the round-trip fee is paid."""
    ok: bool              # the net profit at target is meaningful
    fee: float            # round-trip fee, $
    net_target: float     # $ kept if the target is hit
    net_risk: float       # $ lost if the stop is hit, fee included
    reason: str

    @property
    def net_rr(self) -> float | None:
        """Reward : risk after the fee, or None when there is no risk."""
        return self.net_target / self.net_risk if self.net_risk > 0 else None


def order_fee(qty: float) -> float:
    """USD equity order: $0.01 a share, at least ``ORDER_FEE``. The tariff bills a fraction as
    the next whole share, once per order: pass the order's total, never one partial fill."""
    if not math.isfinite(qty) or qty <= 0:
        raise ValueError("invalid order quantity")
    return max(ORDER_FEE, math.ceil(round(qty, 6)) / 100)


def round_trip_fee(qty: float) -> float:
    return 2 * order_fee(qty)


def shares_with_fee(budget: float, price: float) -> float:
    """Fractional units purchasable within a cash budget including entry commission."""
    if not math.isfinite(budget) or not math.isfinite(price) or price <= 0 or budget <= ORDER_FEE:
        raise ValueError("invalid cash budget or price")
    qty = (budget - ORDER_FEE) / price
    if order_fee(qty) == ORDER_FEE:
        return qty
    # The fee steps up a cent just above each whole share, so just past a step the budget
    # may not reach: search the (still increasing) total cost instead of dividing.
    lo, hi = 0.0, qty
    for _ in range(60):
        mid = (lo + hi) / 2
        if mid * price + order_fee(mid) <= budget:
            lo = mid
        else:
            hi = mid
    return lo


def entry_check(entry: float, stop: float, target: float,
                stake: float = STAKE_USD) -> EntryCheck:
    """Is a long of ``stake`` dollars worth its fee? Yes when what the target pays,
    minus the round-trip fee, is at least ``MIN_NET_TO_FEE`` times the fee."""
    entry, stop, target, stake = (float(x) for x in (entry, stop, target, stake))
    if (not all(map(math.isfinite, (entry, stop, target, stake)))
            or not 0 < round(stop, 4) < round(entry, 4) < round(target, 4)
            or stake <= 0 or round(stake / entry, 4) <= 0):
        return EntryCheck(False, ACCOUNT_FEE, -ACCOUNT_FEE, ACCOUNT_FEE, "invalid long geometry or size")
    qty = round(stake / entry, 4)
    gross = qty * (target - entry)
    fee = round_trip_fee(qty)
    drag = round_trip_cost(entry) * qty
    net = gross - fee - drag
    need = MIN_NET_TO_FEE * fee
    ok = net >= need - 1e-9
    return EntryCheck(
        ok, fee, net, qty * (entry - stop) + fee + drag,
        f"target pays ${gross:.2f}, ${net:.2f} after ${fee:.2f} fees and ${drag:.2f} drag "
        f"({'at least' if ok else 'under'} the ${need:.2f} minimum)")


def round_trip_cost(entry: float) -> float:
    """$/share for one round trip at ``entry``."""
    return max(PER_SHARE, float(entry) * BPS / 1e4)


# What a trade's net was charged. Only MODELED is the full contract on simulated fills.
MODELED = "modeled"         # simulated fills: the fee and the modeled drag, both booked
FEE_ONLY = "fee only"       # older book row: the fee was booked, its drag never recorded
NO_COSTS = "no costs"       # oldest book rows: nothing was booked, so net equals gross
ESTIMATED = "pending broker commission"
ACTUAL = "actual"           # broker executions: real commissions, the spread is in the fills
NORMALIZED = "normalized"   # a comparison under one set of costs, never a booked result

# Closes that took PER_SHARE off the exit price of a managed trade before drag was recorded.
_SPREAD_IN_EXIT = frozenset({"eod", "weekend_flat"})


@dataclass(frozen=True)
class PnL:
    """One result in parts: ``net_usd = gross_usd - fee_usd - (drag_usd or 0)``.
    ``drag_usd`` None means the execution cost of the trade is unknown, not zero."""
    basis: str
    gross_usd: float
    fee_usd: float
    drag_usd: float | None
    net_usd: float
    gross_r: float | None = None        # both in units of the original risk
    net_r: float | None = None


def drag_per_share(trade: dict) -> float | None:
    """The round-trip drag recorded with a book row; None when it was never recorded."""
    own = trade.get("drag_per_share")
    return own if own is not None else (trade.get("snapshot") or {}).get("drag_per_share")


def cost_basis(trade: dict) -> str:
    if drag_per_share(trade) is not None:
        return MODELED
    return FEE_ONLY if trade.get("fee_usd") else NO_COSTS


def _pnl(trade: dict, basis, gross, fee, drag, net) -> PnL:
    entry, stop = trade["entry"], trade.get("init_stop") or trade.get("stop")
    risk = (entry - stop) * trade["shares"] if stop else 0.0
    return PnL(basis, gross, fee, drag, net, *((gross / risk, net / risk) if risk > 0 else ()))


def booked_pnl(trade: dict) -> PnL | None:
    """The booked result of a closed book row, in parts; None without an exit fill.
    An older row keeps the P&L it was booked with: nothing is charged afterwards."""
    if trade.get("exit_price") is None:
        return None
    fee, per_share = trade.get("fee_usd") or 0.0, drag_per_share(trade)
    if per_share is None:
        net = trade["pnl_usd"]
        return _pnl(trade, cost_basis(trade), net + fee, fee, None, net)
    entry, qty, price = trade["entry"], trade["shares"], trade["exit_price"]
    return _pnl(trade, MODELED, (price - entry) * qty, fee, per_share * qty,
                simulated_net(entry, price, qty, fee, per_share))


def open_pnl(trade: dict, price: float, orders: int = 2) -> PnL:
    """A held position at ``price``. ``orders`` it has paid for: 2 = as if sold now (the
    portfolio panel), 1 = only its buy (the daily reports, where the sale's half of the
    fee and of the drag belongs to the day it is sold)."""
    part, qty, per_share = orders / 2, trade["shares"], drag_per_share(trade)
    gross, fee = (price - trade["entry"]) * qty, (trade.get("fee_usd") or 0.0) * part
    drag = None if per_share is None else per_share * qty * part
    return _pnl(trade, cost_basis(trade), gross, fee, drag, gross - fee - (drag or 0.0))


def normalized_pnl(trade: dict, fee: float | None = None) -> PnL | None:
    """A closed book row repriced from its raw fills under today's fee and drag, whatever
    it was booked with. Only for comparing older and newer trades, and always shown under
    that name: the booked result is ``booked_pnl``."""
    if trade.get("exit_price") is None:
        return None
    entry, qty, price = trade["entry"], trade["shares"], trade["exit_price"]
    if (drag_per_share(trade) is None and trade.get("managed")
            and trade.get("close_reason") in _SPREAD_IN_EXIT):
        price += PER_SHARE                  # back to the raw print, so it counts once
    fee = round_trip_fee(qty) if fee is None else fee
    drag = round_trip_cost(entry)
    return _pnl(trade, NORMALIZED, (price - entry) * qty, fee, drag * qty,
                simulated_net(entry, price, qty, fee, drag))


def simulated_net(entry, exit_price, qty, fee=None, drag=None):
    """Raw prints in, net dollars out. Never reprice actual broker executions."""
    fee = round_trip_fee(qty) if fee is None else fee
    d = round_trip_cost(entry) if drag is None else drag
    if (not all(map(math.isfinite, (entry, exit_price, qty, fee, d)))
            or min(entry, exit_price, qty) <= 0 or min(d, fee) < 0):
        raise ValueError("invalid execution or costs")
    return (exit_price - entry - d) * qty - fee


def net_r(entry, stop, gross_r, stake=STAKE_USD, drag=None):
    q = round(stake / entry, 4)
    d = round_trip_cost(entry) if drag is None else drag
    return gross_r - (d + round_trip_fee(q) / q) / (entry - stop)


def cost_r(entry: float | None, stop: float | None) -> float | None:
    """The round-trip drag in R, without the fee (``net_r`` charges both), for a long with this entry and stop, or None when the
    geometry is unknown or degenerate."""
    if entry is None or stop is None:
        return None
    risk = float(entry) - float(stop)
    if risk <= 0:
        return None
    return round_trip_cost(entry) / risk


def risk_pct(entry: float | None, stop: float | None) -> float | None:
    """Stop distance in % of entry, or None."""
    if entry is None or stop is None or float(entry) <= 0 or float(entry) <= float(stop):
        return None
    return (float(entry) - float(stop)) / float(entry) * 100


def drag_pct(entry: float) -> float:
    """The modeled round-trip drag in % of the entry price."""
    return round_trip_cost(entry) / float(entry) * 100


def net_dollars(avg_pct: float, stake: float, fee: float = ACCOUNT_FEE) -> float:
    """What one average trade leaves on ``stake``; ``avg_pct`` is its move after drag."""
    return stake * avg_pct / 100 - fee


def breakeven_stake(avg_pct: float, fee: float = ACCOUNT_FEE) -> float:
    """The stake at which the average move after drag pays the fixed fee (inf if no edge)."""
    return fee / (avg_pct / 100) if avg_pct > 0 else math.inf


def account_view(moves: Iterable[tuple[float, float]], stakes=ACCOUNT_STAKES,
                 fee: float = ACCOUNT_FEE, prices=None) -> dict:
    """``{n, avg_gross_pct, avg_drag_pct, net: {stake: $}, breakeven_stake}`` for a list
    of trades, each ``(gross % move between the raw fills, its drag in %)``. Net is after
    the drag and the fee."""
    xs = [(float(g), float(d)) for g, d in moves]
    if not xs:
        return {"n": 0, "avg_gross_pct": None, "avg_drag_pct": None, "net": {},
                "breakeven_stake": None}
    gross, drag = (sum(x[i] for x in xs) / len(xs) for i in (0, 1))
    if prices is not None:
        prices = list(prices)
        if len(prices) != len(xs):
            raise ValueError("one entry price required per trade")
        def average(stake):
            return sum(net_dollars(g - d, stake, round_trip_fee(round(stake / px, 4)))
                       for (g, d), px in zip(xs, prices)) / len(xs)
        lo, hi = 0.0, 1.0
        while hi < 1e9 and average(hi) < 0:
            hi *= 2
        if average(hi) < 0:
            be = math.inf
        else:
            for _ in range(45):
                mid = (lo + hi) / 2
                if average(mid) >= 0:
                    hi = mid
                else:
                    lo = mid
            be = hi
        return {"n": len(xs), "avg_gross_pct": gross, "avg_drag_pct": drag,
                "net": {s: average(s) for s in stakes}, "breakeven_stake": be}
    return {"n": len(xs), "avg_gross_pct": gross, "avg_drag_pct": drag,
            "net": {s: net_dollars(gross - drag, s, fee) for s in stakes},
            "breakeven_stake": breakeven_stake(gross - drag, fee)}
