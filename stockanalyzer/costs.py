"""Trading costs: the entry gate every bot obeys, and one cost basis for reports.

**The gate** (``entry_check``) decides trades. A round trip costs a fixed $5 ($2.50 to
buy, $2.50 to sell) whatever the stake, so a bot enters only when the profit at its
target, after that fee, is at least ``MIN_NET_TO_FEE`` times the fee. On the book's
$1,000 stake that is $15 gross / $10 net, a target at least 1.5% away.
``virtualbook.open_position`` applies it, so the app, the radar worker and the replay
share it; the backtests and the broker router call it too.

**The reports** (the replay A/B, ``algolab/analyze.py``) put every bot and setup on the
same footing (``docs/plans/2026-11-10-daytrade-optimization-plan.md``, F3 and F6), in
two views:
- **R basis.** A round trip costs ``max($0.02/share, 10 bps of price)``. The flat
  $0.02 is what the book and the setups harness already charge; the 10 bps floor
  covers spread and slippage on the higher-priced names, where $0.02 is close to
  nothing. Expressed in R it is ``cost / (entry - stop)``.
- **Account basis.** The user's own trades are a fixed dollar stake with a fixed
  dollar fee ($2.50 + $2.50). What a setup earns per trade is its average gross %
  move times the stake, minus the fee.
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
CAPITAL_USD = 10_000.0    # what every bot has to trade with
MAX_ENTRY_USD = 2000.0    # the most any bot puts into one position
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
    if not entry > 0:
        return EntryCheck(False, ACCOUNT_FEE, -ACCOUNT_FEE, ACCOUNT_FEE, "no entry price")
    gross = stake * (target / entry - 1)
    net = gross - ACCOUNT_FEE
    need = MIN_NET_TO_FEE * ACCOUNT_FEE
    ok = net >= need - 1e-9
    return EntryCheck(
        ok, ACCOUNT_FEE, net, stake * (1 - stop / entry) + ACCOUNT_FEE,
        f"target pays ${gross:.2f}, ${net:.2f} after the ${ACCOUNT_FEE:.2f} fee "
        f"({'at least' if ok else 'under'} the ${need:.2f} minimum)")


def round_trip_cost(entry: float) -> float:
    """$/share for one round trip at ``entry``."""
    return max(PER_SHARE, float(entry) * BPS / 1e4)


def cost_r(entry: float | None, stop: float | None) -> float | None:
    """The round-trip cost in R for a long with this entry and stop, or None when the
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


def net_dollars(avg_gross_pct: float, stake: float, fee: float = ACCOUNT_FEE) -> float:
    """What one average trade leaves on ``stake`` after the fixed fee."""
    return stake * avg_gross_pct / 100 - fee


def breakeven_stake(avg_gross_pct: float, fee: float = ACCOUNT_FEE) -> float:
    """The stake at which the average trade pays the fixed fee (inf if no edge)."""
    return fee / (avg_gross_pct / 100) if avg_gross_pct > 0 else math.inf


def account_view(gross_pcts: Iterable[float], stakes=ACCOUNT_STAKES,
                 fee: float = ACCOUNT_FEE) -> dict:
    """``{n, avg_gross_pct, net: {stake: $}, breakeven_stake}`` for a list of
    per-trade gross % moves (exit / entry − 1, in %)."""
    xs = [float(x) for x in gross_pcts if x is not None and math.isfinite(float(x))]
    if not xs:
        return {"n": 0, "avg_gross_pct": None, "net": {}, "breakeven_stake": None}
    avg = sum(xs) / len(xs)
    return {"n": len(xs), "avg_gross_pct": avg,
            "net": {s: net_dollars(avg, s, fee) for s in stakes},
            "breakeven_stake": breakeven_stake(avg, fee)}
