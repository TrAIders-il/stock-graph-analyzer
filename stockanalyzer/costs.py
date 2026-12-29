"""Trading costs: the entry gate every bot obeys, and one cost basis for reports.

**The gate** (``entry_check``) decides trades. A round trip costs a fixed $5 ($2.50 to
buy, $2.50 to sell) whatever the stake, so a bot enters only when the profit at its
target, after that fee, is at least ``MIN_NET_TO_FEE`` times the fee. On the book's
$1,000 stake that is $15 gross / $10 net, a target at least 1.5% away.
``virtualbook.open_position`` applies it, so the app, the radar worker and the replay
share it; the backtests and the broker router call it too.

**The result of a trade** (``booked_pnl``, ``open_pnl``) is one contract, used by the book,
the reports, the exports, the replay and the gate (``docs/accounting.md``):

    net = gross - commission - execution drag

Gross is the move between the raw fills. Commission is the broker fee. Drag is the modeled
spread and slippage (``round_trip_cost``); it is charged beside the fill, never inside it, so
it counts once. ``PnL.basis`` says what a net was charged: see the constants below.

**The reports** (the replay A/B, ``algolab/analyze.py``) put every bot and setup on the
same footing (``docs/plans/2026-11-10-daytrade-optimization-plan.md``, F3 and F6), in
two views:
- **R basis.** A round trip costs ``max($0.02/share, 10 bps of price)``. The flat
  $0.02 is what the book and the setups harness already charge; the 10 bps floor
  covers spread and slippage on the higher-priced names, where $0.02 is close to
  nothing. Expressed in R it is ``cost / (entry - stop)``.
- **Account basis.** The user's own trades are a fixed dollar stake with a fixed
  dollar fee ($2.50 + $2.50). What a setup earns per trade is its average % move
  after drag times the stake, minus the fee.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

PER_SHARE = 0.02          # flat round-trip $/share (the book's _SPREAD_PER_SHARE)
BPS = 10.0                # round-trip floor in basis points of price
ORDER_FEE = 2.5           # the user's broker fee per order (one buy or one sell), $
ACCOUNT_FEE = 2 * ORDER_FEE        # per round trip, $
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
    net = gross - ACCOUNT_FEE
    need = MIN_NET_TO_FEE * ACCOUNT_FEE
    ok = net >= need - 1e-9
    return EntryCheck(
        ok, ACCOUNT_FEE, net, qty * (entry - stop) + ACCOUNT_FEE,
        f"target pays ${gross:.2f}, ${net:.2f} after the ${ACCOUNT_FEE:.2f} fee "
        f"({'at least' if ok else 'under'} the ${need:.2f} minimum)")


def round_trip_cost(entry: float) -> float:
    """$/share for one round trip at ``entry``."""
    return max(PER_SHARE, float(entry) * BPS / 1e4)


# What a trade's net was charged. Only MODELED is the full contract on simulated fills.
MODELED = "modeled"         # simulated fills: the fee and the modeled drag, both booked
FEE_ONLY = "fee only"       # older book row: the fee was booked, its drag never recorded
NO_COSTS = "no costs"       # oldest book rows: nothing was booked, so net equals gross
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


def normalized_pnl(trade: dict, fee: float = ACCOUNT_FEE) -> PnL | None:
    """A closed book row repriced from its raw fills under today's fee and drag, whatever
    it was booked with. Only for comparing older and newer trades, and always shown under
    that name: the booked result is ``booked_pnl``."""
    if trade.get("exit_price") is None:
        return None
    entry, qty, price = trade["entry"], trade["shares"], trade["exit_price"]
    if (drag_per_share(trade) is None and trade.get("managed")
            and trade.get("close_reason") in _SPREAD_IN_EXIT):
        price += PER_SHARE                  # back to the raw print, so it counts once
    drag = round_trip_cost(entry)
    return _pnl(trade, NORMALIZED, (price - entry) * qty, fee, drag * qty,
                simulated_net(entry, price, qty, fee, drag))


def simulated_net(entry, exit_price, qty, fee=ACCOUNT_FEE, drag=None):
    """Raw prints in, net dollars out. Never reprice actual broker executions."""
    d = round_trip_cost(entry) if drag is None else drag
    if (not all(map(math.isfinite, (entry, exit_price, qty, fee, d)))
            or min(entry, exit_price, qty) <= 0 or min(d, fee) < 0):
        raise ValueError("invalid execution or costs")
    return (exit_price - entry - d) * qty - fee


def net_r(entry, stop, gross_r, stake=STAKE_USD, drag=None):
    q = round(stake / entry, 4)
    d = round_trip_cost(entry) if drag is None else drag
    return gross_r - (d + ACCOUNT_FEE / q) / (entry - stop)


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
                 fee: float = ACCOUNT_FEE) -> dict:
    """``{n, avg_gross_pct, avg_drag_pct, net: {stake: $}, breakeven_stake}`` for a list
    of trades, each ``(gross % move between the raw fills, its drag in %)``. Net is after
    the drag and the fee."""
    xs = [(float(g), float(d)) for g, d in moves]
    if not xs:
        return {"n": 0, "avg_gross_pct": None, "avg_drag_pct": None, "net": {},
                "breakeven_stake": None}
    gross, drag = (sum(x[i] for x in xs) / len(xs) for i in (0, 1))
    return {"n": len(xs), "avg_gross_pct": gross, "avg_drag_pct": drag,
            "net": {s: net_dollars(gross - drag, s, fee) for s in stakes},
            "breakeven_stake": breakeven_stake(gross - drag, fee)}
