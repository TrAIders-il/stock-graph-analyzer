"""One regression per defect in ``docs/bot-audit-64ef514/checks.txt``.

That file holds what the audit's probes (``check.py``) printed on 64ef514. Each test here
is one of its lines, named after it, and asserts the repaired answer with the numbers the
probe used. The wider behavior has its own tests; this is the list that must stay fixed.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import pandas as pd
import pytest

from scripts import algo_gate as gate, algo_replay_ab as ab
from stockanalyzer import (
    bar_archive, costs, etf_links, manage, replay, setup_bots, traders, virtualbook,
)
from stockanalyzer.analysis import asof, daycard
from stockanalyzer.brokers.router import realized_today
from stockanalyzer.setups import level_fade, reversal
from tests.test_setups import DAY, _flat, _hist


# ── the gate ───────────────────────────────────────────────────────────────── #

@pytest.mark.parametrize("module", [
    "costs", "scored_bots", "sectors", "replay_scan", "db/repositories/trades",
    "portfoliobots/rules", "portfoliobots/engine", "brokers/router", "etf_links",
    "bot_switches", "bar_archive",
    # found with the same probe since: what those modules store, and the bot registry
    "traders", "brokers/ledger", "db/repositories/broker_ledger", "db/repositories/etf_links",
    "db/repositories/bot_switches", "db/repositories/portfolio_bots",
    "db/repositories/ohlcv", "db/repositories/api_cache"])
def test_unclassified(module):
    assert gate._area(f"stockanalyzer/{module}.py") in ("core", "inputs", "execution")


def _row(day="2026-10-20", **kw):
    trade = {"trader": "bot-gap-mgd", "setup": "orb", "family": "orb", "in": "10:10",
             "out": "11:00", "entry": 100.0, "stop": 99.0, "exit": 101.0, "r": 1.0,
             "pnl_usd": 5.0, "stake": 1000.0}
    return {("X", day): {"trades": [{**trade, **kw}]}}


@pytest.mark.parametrize("name,base,change,code", [
    ("error", {}, {("X", "2026-10-20"): {"error": "unavailable", "trades": []}}, 2),
    ("error on both sides", *[{("X", "2026-10-20"): {"error": "unavailable", "trades": []}}] * 2, 2),
    ("bad parity", _row(), {k: {**v, "parity": ["entry differs"]} for k, v in _row().items()}, 2),
    ("no rows", {}, {}, 2),
    ("no rows on one side", _row(), {}, 2),
    ("stake", _row(), _row(stake=2000.0, pnl_usd=15.0), 1),
    ("stop", _row(r=0.0, exit=100.0), _row(r=0.0, exit=100.0, stop=98.0), 1),
    ("identical", _row(), _row(), 0),
])
def test_replay_exit(name, base, change, code):
    assert ab.exit_code(ab.compare(base, change)) == code


def test_losing_addition():
    quiet = {("X", "2026-10-20"): {"trades": []}}
    cmp_ = ab.compare(quiet, _row(r=-1.0, exit=99.0, pnl_usd=-15.0))
    assert cmp_["added"]["bot-gap-mgd"]["r"] == -1.0     # shown on its own, not hidden in the book
    assert ab.exit_code(cmp_) == 1                       # a difference, never "no change"


def test_paired_stats_on_two_dates_read_nothing():
    out = ab.paired_stats([("2026-10-20", 1, False), ("2026-10-21", 1.1, False)])
    assert out["t"] == 21.0 and out["reading"] == "no measured difference"


def test_tail():
    base, change = {}, {}
    for day, move in zip(("2026-10-20", "2026-10-21", "2026-10-22"), (-5, 1, 1)):
        base |= _row(day)
        change |= _row(day, r=1 + move, exit=101 + move, pnl_usd=5 + 10 * move)
    cmp_ = ab.compare(base, change)
    assert cmp_["book"][1]["r"] - cmp_["book"][0]["r"] == -3.0      # the full sample stays in the totals
    assert cmp_["noise"] and all("review required, retain the full sample" in x for x in cmp_["noise"])
    assert ab.exit_code(cmp_) != 0


def test_managed_reconstruction():
    trade = next(iter(_row().values()))["trades"][0]
    assert ab.trade_basis(trade)[1] == pytest.approx(1.0)            # 100 → 101 is 1%, not 1.02%


# ── the decision ───────────────────────────────────────────────────────────── #

def test_one_low_is_one_vote():
    support, _ = daycard._levels({}, 100.1, None, 100)
    card = NS(supports=support, session_low=100, battle_zones=[])
    assert support == [100] and reversal._support_confidence(card, 100, .4) == 1


def test_bad_geometry():
    check = costs.entry_check(100, 101, 102)
    assert not check.ok and "invalid" in check.reason


def test_breakeven_on_ten_shares():
    stop = manage.breakeven_stop(100, 10, costs.ACCOUNT_FEE)
    assert costs.simulated_net(100, stop, 10) >= -1e-9
    assert costs.simulated_net(100, stop - 0.01, 10) < 0             # and not a cent higher


def test_gap():
    bars = pd.DataFrame([dict(open=95, low=94, high=97, close=96)])
    assert replay.judge_intraday(bars, 100, 99, 102, 2) == ("stop", -5.0)


def test_loss_after_reopening():
    fills = [NS(symbol="X", side=s, qty=q, price=p, commission=0)
             for s, q, p in (("buy", 10, 100), ("sell", 10, 96), ("buy", 1, 95))]
    assert realized_today(fills[:2]) == realized_today(fills) == -40.0


def test_volume_prefix_and_full():
    idx = pd.date_range("2026-10-20 09:30", periods=12, freq="5min", tz=asof.ET)
    vol = pd.DataFrame({"volume": [100] * 5 + [10000] + [300] * 6}, index=idx)
    assert (bar_archive.repaired_volume(vol[:6]).iloc[5]
            == bar_archive.repaired_volume(vol).iloc[5] == 100.0)


def test_the_half_hour_at_09_45_is_the_reconstructed_one():
    five = pd.date_range("2026-10-20 09:30", periods=6, freq="5min", tz=asof.ET)
    i5 = pd.DataFrame({"open": 10.0, "high": 11.0, "low": 9.0, "volume": 100.0,
                       "close": [10.1, 10.2, 10.3, 10.4, 99.0, 98.0]}, index=five)
    i30 = pd.DataFrame({"open": 10.0, "high": 99.0, "low": 9.0, "close": 98.0, "volume": 600.0},
                       index=five[:1])
    known = asof.half_hours(i5, i30, asof.decision_at(five[3])).iloc[-1]
    assert (known["close"], known["volume"]) == (10.4, 400.0)        # through 09:50, no later


# ── exposure ───────────────────────────────────────────────────────────────── #

def _no_frames(*_a, **_k):
    raise RuntimeError("feed down")


@pytest.mark.parametrize("first,second", [("LNG", "INV"), ("INV", "LNG")])
def test_a_long_and_inverse_pair_while_the_underlying_is_missing(owner, monkeypatch, first, second):
    """Neither fund may stand in for the missing stock, and one bot never holds both."""
    monkeypatch.setattr(setup_bots, "_REF_MEMO", {})
    etf_links.set_link("LNG", "ROOT", 2, user_id=owner)
    etf_links.set_link("INV", "ROOT", -2, user_id=owner)
    hist = _hist(_flat(DAY, 100))
    now = pd.Timestamp(f"{DAY} 11:00", tz="America/New_York")
    for fund, leverage in (("LNG", 2), ("INV", -2)):
        ref = setup_bots.reference(fund, owner, provider=NS(fetch_cached=_no_frames))
        assert ref == {"reference_required": True, "ref_leverage": leverage}
        ctx = setup_bots.live_context(hist["i5"], hist["daily"], 100.0, now, **ref)
        assert ctx.ref_session is None and ctx.market_sign == (1 if leverage > 0 else -1)
        for cfg in level_fade.VARIANTS:
            dec = level_fade.signal(ctx, cfg)
            assert not dec.fired and dec.reason == "missing required underlying"

    kw = dict(entry=100, stop=98, target=104, now=now.timestamp(), user_id=owner)
    assert virtualbook.open_position(ticker=first, trader="sb-mkt", **kw)
    assert virtualbook.open_position(ticker=second, trader="sb-mkt", **kw) is None
    assert virtualbook.open_position(ticker="ROOT", trader="sb-mkt", **kw) is None
    assert virtualbook.open_position(ticker=second, trader="sb-am-bias", **kw)   # another bot may


def test_unreadable_links_are_not_an_unlinked_ticker(owner, monkeypatch):
    monkeypatch.setattr(etf_links, "load", _no_frames)
    assert setup_bots.reference("INV", owner) == {"reference_required": True}


def test_the_registry_still_lists_the_bots_the_audit_read():
    """Identifiers are permanent (``traders``): a repair never renames or drops one."""
    audited = {"me", "bot-GO", "bot-70", "bot-gap-mgd", "rev-trend-confirm", "rev-strong-touch",
               "rev-trend-vol", "rev-strong-vol", "sb-am-bias", "sb-mkt", "xfade-dbl-bottom",
               "xfade-chop", "xfade-early-1r", "bot-gap-score", "xfade-score", "lvl-52w-s2"}
    assert audited <= {t.name for t in traders.registry()}
