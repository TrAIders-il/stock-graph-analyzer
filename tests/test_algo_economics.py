from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts import algo_economics as econ, algo_gate, algo_replay_ab as ab
from stockanalyzer import costs
from stockanalyzer.analysis.asof import half_hours


def test_cannot_see_future_30_minute_close_or_volume():
    idx = pd.date_range("2026-12-23 09:30", periods=6, freq="5min", tz="America/New_York")
    bars = pd.DataFrame(dict(open=10, high=11, low=9, close=10, volume=100), index=idx)
    full = bars.iloc[:1].copy()
    full.loc[idx[0], ["high", "close", "volume"]] = [99, 98, 9999]
    assert half_hours(bars, full, idx[4]).iloc[-1].tolist() == [10, 11, 9, 10, 400]
    assert half_hours(bars, full, idx[0] + pd.Timedelta(minutes=30)).equals(full)
    assert half_hours(bars.drop(idx[1]), full, idx[4]).empty


def test_price_includes_both_costs_once_and_uses_original_stop():
    t = dict(entry=100, stop=98, target=102, shares=10, raw_exit=102,
             why="target_hit", fee_usd=5)
    p = econ.price_trade(t, costs)
    assert p["net_usd"] == 14 and p["stress_usd"] == 13 and p["r"] == .7
    assert p["binary_be"] == pytest.approx(.65)
    assert econ.price_trade(dict(t, shares=20), costs)["net_usd"] == 33
    assert econ.price_trade(dict(t, raw_exit=95), costs)["r"] == -2.8
    for bad in [dict(why="open"), dict(stop=101), dict(shares=0), dict(target=float("nan"))]:
        with pytest.raises(ValueError):
            econ.price_trade({**t, **bad}, costs)


def test_etf_loss_cap_and_no_double_leverage():
    assert econ.risk_qty(20, 19, 22, 20, 1000, 5, .02) == 14
    assert econ.risk_qty(20, 19, 22, 20, 1000, 5, .02, gap=.5) == 9
    assert econ.risk_qty(20, 19, 22, 20, 100, 5, .02) == 4
    assert econ.risk_qty(20, 19, 22, 5, 100, 5, .02) == 0


def test_bad_inputs_and_duration_or_size_changes_are_visible():
    assert ab.exit_code(ab.compare({}, {})) == 2
    k = ("TEST", "2026-01-02")
    a = {k: {"trades": []}}
    for b in ({k: {"error": "no bars"}}, {k: {"parity": ["failed"]}}, {}):
        assert ab.exit_code(ab.compare(a, b)) == 2
    t = {"trader": "test", "setup": "s", "in": "10:00", "out": "11:00",
         "entry": 100, "exit": 102, "r": 1}
    for extra in [dict(stake=2000), dict(stop=98), dict(target=102), dict(held_until="11:05")]:
        assert ab._tkey(t) != ab._tkey({**t, **extra})
    assert ab.paired_stats([("d1", 1, False), ("d2", 1.1, False)])["reading"] == "no measured difference"


def test_day_series_keeps_skipped_days_and_losses():
    keys = [("X", str(d)) for d in pd.date_range("2025-01-01", periods=40)]
    base = {k: {"trades": []} for k in keys}
    def trade(x):
        return {"trades": [dict(trader="A", net_usd=x, stress_usd=x-1)]}
    change = {**base, keys[0]: trade(-50), keys[2]: trade(10)}
    row = econ.evidence(base, change)["A"]
    assert row["edge"] == "insufficient" and row["days"] == 40
    assert row["drawdown"] == 50 and row["net_usd"] == -40
    assert row["change"] == "new" and row["active"] == 2


def test_collection_failure_stops_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(algo_gate.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=2, stdout="ERROR collection", stderr=""))
    with pytest.raises(RuntimeError):
        algo_gate.run_pytest(tmp_path, tmp_path)
    assert algo_gate._area("stockanalyzer/costs.py") == "core"
    assert algo_gate._area("stockanalyzer/portfoliobots/rules.py") == "core"


def test_inverse_etf_has_separate_cash_attribution_and_sampled_days_abstain():
    base = {("ABC", str(i)): {"replayed": False, "trades": []} for i in range(40)}
    change = {k: {"replayed": True, "trades": [dict(trader="X", net_usd=5, stress_usd=3,
                                                        family="orb", exposure="-2x ROOT")]}
              for k in base}
    row = econ.evidence(base, change, by_exposure=True)["X / -2x ROOT"]
    assert row["net_usd"] == 200 and row["selected"] and row["daily_ci"] is None
    assert row["edge"] == "insufficient"


def test_history_is_checked_independently_of_probe_schema(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(algo_gate.subprocess, "run", lambda *args, **kw:
                        SimpleNamespace(returncode=0, stdout="", stderr=""))
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"errors": {}, "plans": {}}))
    assert algo_gate.run_probe(path, tmp_path, path)["errors"] == {}
    path.write_text(json.dumps({"errors": 1, "verdict": 0}))
    with pytest.raises(RuntimeError):
        algo_gate.run_history(tmp_path, "base", "fast", tmp_path)
    path.write_text(json.dumps({"errors": 0, "verdict": 0}))
    assert algo_gate.run_history(tmp_path, "base", "fast", tmp_path)["verdict"] == 0


@pytest.mark.parametrize("qty, fee", [(249, 5), (250, 5), (251, 5.02), (500, 10), (1000, 20)])
def test_israel_tariff_on_fund_units(qty, fee):
    assert costs.round_trip_fee(qty) == fee
    trade = dict(entry=20, stop=19, target=22, raw_exit=22, shares=qty, why="target", fee_usd=5)
    assert econ.price_trade(trade, costs)["net_usd"] == pytest.approx(1.98 * qty - fee)
    assert costs.entry_check(20, 19, 22, qty * 20).fee == fee


# ── one shared cash account ─────────────────────────────────────────────────── #
MON, TUE = "2026-12-07", "2026-12-08"


def _order(trader="bot", start="10:00", end="10:30", exit_=22.0, entry=20.0, stop=19.0, target=22.0,
           stake=1000.0, **kw):
    return {"trader": trader, "setup": "s", "family": "setups", "in": start, "out": end, "entry": entry,
            "stop": stop, "target": target, "stake": stake, "shares": stake / entry, "fee_usd": 5.0,
            "raw_exit": exit_, "why": "target", **kw}


def _day(ticker, *trades, day=MON, later=()):
    return {"ticker": ticker, "day": day, "trades": list(trades), "later": list(later)}


def _account(rows, links=(), cash=10_000, **kw):
    return ab.shared_account(rows, list(links), cash, **kw)


def test_shared_account_reserves_commission_and_waits_for_settlement():
    """$1,000 of stock costs $1,002.50. Money from a sale buys again the next bank day."""
    rows = [_day("A", _order()), _day("B", _order(start="11:00", end="12:00")), _day("C", _order(), day=TUE)]
    assert _account(rows, cash=1002.49)["reasons"] == {"no cash left": 3}
    view = _account(rows, cash=1002.5, monthly_data=9)
    assert (view["accepted"], view["reasons"]) == (2, {"cash not settled yet": 1})
    one = 50 * 2 - 5 - 50 * costs.round_trip_cost(20)
    assert view["net_usd"] == pytest.approx(2 * one) and view["net_after_data_usd"] == pytest.approx(2 * one - 9)


@pytest.mark.parametrize("sale, buys", [
    ("2026-01-16", {"2026-01-20": True}),               # Friday sale, Monday holiday: Tuesday
    ("2026-10-09", {"2026-10-12": False, "2026-10-13": True}),   # Columbus Day trades, never settles
])
def test_a_friday_sale_before_a_monday_holiday_settles_on_tuesday(sale, buys):
    for day, ok in buys.items():
        view = _account([_day("A", _order(), day=sale), _day("B", _order(), day=day)], cash=1010)
        assert view["accepted"] == 1 + ok, day


def test_the_account_never_holds_one_symbol_or_one_underlying_twice():
    from stockanalyzer.etf_links import EtfLink
    links = [EtfLink("LNG", "X", 2), EtfLink("INV", "X", -2)]
    held = _day("LNG", _order(end="11:00"))
    for other, start, reason in (("LNG", "10:30", "already"), ("INV", "10:30", "opposite"),
                                 ("X", "10:30", "overlap"),
                                 ("LNG", "11:00", "already"),       # leaves inside this very bar
                                 ("INV", "11:00", "opposite")):
        view = _account([held, _day(other, _order("other", start, "12:00"))], links)
        assert (view["accepted"], view["reasons"]) == (1, {reason: 1}), (other, start)
    for free in (("LNG", "11:05"), ("INV", "11:05"), ("Y", "10:30")):
        assert _account([held, _day(free[0], _order("other", free[1], "12:00"))], links)["accepted"] == 2


def test_the_report_keeps_bots_with_an_unreliable_replay_apart():
    """A reversal bot buys first and takes the fund. Without it the setup gets its trade."""
    rows = [_day("A", _order("rev-x", start="10:00", exit_=19), _order("xfade-x", start="10:05", exit_=22))]
    whole = ab.account_views(rows, [], 10_000, strategies=["rev-x", "xfade-x"])
    sure = whole["finished_bars"]
    assert whole["reasons"] == {"already": 1} and whole["net_usd"] < 0 < sure["net_usd"]
    assert (sure["accepted"], sure["refused"]) == (1, 0)
    text = ab.render_account({"change": whole}, "m", replayed=3, days=10)
    assert "| change | finished-bar bots | +" in text and "3 of 10 ticker-days" in text
    assert "not a result yet" not in ab.render_account({"change": whole}, "m", replayed=10, days=10)


def test_router_screen_counts_first_signals_and_never_uses_exit_outcomes():
    rows = [_day("A", _order(), _order("rev-x"), _order(target=20.50),
                 _order(stop=17), _order(entry=400, stop=390, target=450),
                 _order(later=True))]
    screen = ab.router_screen(rows, ["bot"])
    assert screen["candidates"] == 4 and screen["eligible"] == 1
    assert screen["no_share"] == screen["geometry_or_cost"] == screen["risk"] == 1
    rows[0]["trades"][0]["raw_exit"] = 17
    assert ab.router_screen(rows, ["bot"]) == screen


def test_a_renamed_bot_has_the_same_economics():
    """Three bots want the same money at the same moment. The best plan gets it, whatever
    the bots are called; the result of the trade plays no part."""
    def view(names, order=1):
        trades = [_order(names[0], target=21.5, exit_=21.5), _order(names[1], target=23, exit_=19),
                  _order(names[2], target=23, exit_=23, stop=18.5)]
        rows = [_day(t, x) for t, x in zip("ABC", trades)][::order]
        return _account(rows, cash=1100, strategies=list(names))["net_usd"]
    first = view(("a", "b", "c"))
    assert first < 0 and all(view(n, o) == first for n in (("z", "y", "x"), ("m", "a", "q")) for o in (1, -1))
    # Even two exits of one plan: the frozen list decides, not the name.
    def twins(a, b):
        return _account([_day("A", _order(a, exit_=22), _order(b, exit_=19))], strategies=[a, b])["net_usd"]
    assert twins("a", "b") == twins("z", "a")


def test_a_refused_bot_may_take_its_next_signal_of_the_day():
    later = _order("b", "13:00", "14:00", later=True)
    blocked = _day("A", _order("a", "10:00", "11:00", target=23), _order("b", "10:05", "11:00"), later=[later])
    view = _account([blocked], later=True)
    assert (view["accepted"], view["refused"], view["later_taken"], view["later_unknown"]) == (2, 1, 1, 0)
    free = _day("A", _order("b", "10:05", "11:00"), later=[later])
    assert _account([free], later=True)["accepted"] == 1                 # one entry a day
    unknown = _account([blocked])
    assert (unknown["accepted"], unknown["later_unknown"]) == (1, 1)


def test_the_account_buys_whole_shares_for_live_bots_only():
    rows = [_day("A", _order("live", entry=600, stop=590, target=630, exit_=630)), _day("B", _order("idea")),
            _day("C", _order("live", entry=1500, stop=1450, target=1700, exit_=1700))]
    view = _account(rows, strategies=["live"])
    assert (view["accepted"], view["too_small"]) == (1, 1)
    assert view["net_usd"] == pytest.approx(30 - 5 - costs.round_trip_cost(600))


def test_an_order_that_never_fills_frees_its_cash_and_makes_no_profit():
    def order(ticker, placed, **kw):
        return dict(ticker=ticker, placed_ts=placed, in_ts=None, out_ts=None, stake=1000, net_usd=None, **kw)
    first = order("A", 0, end_ts=600)
    book = [first, order("B", 300, end_ts=900), order("C", 600, end_ts=None), order("D", 9e9, end_ts=None)]
    econ.allocate(book, [], 1000, lambda *a: [])
    assert [t["refused"] for t in book] == ["", "no cash left", "", "no cash left"]


# ── the frozen comparison ───────────────────────────────────────────────────── #

def test_a_manifest_is_named_by_its_content_and_guards_the_bars(tmp_path):
    (tmp_path / "A.pkl").write_bytes(b"bars")
    import hashlib
    frozen = {"links": {"A": {"link": None}}, "data": {"A": hashlib.sha256(b"bars").hexdigest()}}
    path = ab.write_manifest(frozen, tmp_path)
    other = ab.write_manifest({**frozen, "links": {"A": {"link": {"underlying": "X"}}}}, tmp_path)
    assert path != other and ab.read_manifest(path) == frozen      # a second run overwrites nothing
    assert ab.frozen_bars(tmp_path, "A", frozen) == b"bars"
    (tmp_path / "A.pkl").write_bytes(b"a later fetch")
    with pytest.raises(ValueError, match="bars of A changed"):
        ab.frozen_bars(tmp_path, "A", frozen)
    path.write_text(path.read_text().replace("null", '"X"'))
    with pytest.raises(ValueError, match="changed after it was frozen"):
        ab.read_manifest(path)


def test_each_side_trades_the_bots_its_own_tree_runs_live():
    from pathlib import Path
    from stockanalyzer import setup_bots, traders
    names = ab.live_roster(Path(ab.__file__).resolve().parents[1])
    live = {t.name for t in traders.registry() if t.live}
    assert set(setup_bots.LIVE_VARIANTS) <= set(names) <= live and len(names) == len(set(names))


def test_frozen_manual_link_and_unknown_fund(tmp_path, monkeypatch):
    from stockanalyzer import etf_links
    monkeypatch.setattr(etf_links, "load", lambda user_id: [etf_links.EtfLink("F", "X", -2)])
    monkeypatch.setattr(ab, "fetch_fund_names", lambda ts, path: {
        "S": {"kind": "EQUITY", "names": []},
        "U": {"kind": "ETF", "names": ["Inverse daily fund"]}})
    manifest = ab.freeze_links(["S", "F"], tmp_path, "owner")
    assert manifest["F"]["link"]["leverage"] == -2 and manifest["S"]["link"] is None
    with pytest.raises(ValueError, match="unresolved"):
        ab.freeze_links(["U"], tmp_path)


def test_only_edited_setups_owe_evidence_for_their_variants(tmp_path):
    path = "stockanalyzer/setups/one.py"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text('VARIANTS = [Config("active"), Config("dormant")]')
    static = [dict(path=path, area="core", functions=["signal (changed)"], sensitive=[]),
              dict(path="stockanalyzer/costs.py", area="core", functions=["fee (changed)"], sensitive=[])]
    edited = algo_gate.edited_variants(static, tmp_path)
    assert edited == {"active", "dormant"}
    history = {"all_days": True, "unobserved": ["dormant", "other"], "changed_bots": [], "regressions": [],
               "economics": {"active": {"trades": 3}}, "noise": [],
               "account": dict.fromkeys(("base", "change"), {"net_usd": 0, "drawdown": 0})}
    found, notes = algo_gate.judge(evidence={"claim": "correction"}, static=static, history=history, worse=[],
                                   algo_change=True, behavior=False, edited=edited, failed=[], known_tests=set())
    assert all("dormant" in x for x in found["correctness"]) and len(found["correctness"]) == 2
    assert any("nothing to judge: other" in n for n in notes)


@pytest.mark.parametrize("days,tail", [(30, "normal"), (60, "heavy"), (60, "rare win")])
def test_the_paired_test_keeps_its_error_rate(days, tail):
    """Astra measured 4.85% (30 sessions) and 2.55% (60) of pure noise under p = 1%."""
    from algolab.calibrate import _noise
    rng = np.random.default_rng(7)
    ps = np.array([(econ.paired_test(_noise(rng, days, tail)) or (None, 1.0))[1] for _ in range(3000)])
    assert (ps < .01).mean() < .019 and .025 < (ps < .05).mean() < .075


def test_the_paired_test_needs_six_weeks_and_some_spread():
    assert econ.paired_test([1.0, 2.0] * 14) is None and econ.paired_test([2.0] * 60) is None
    (low, high), p = econ.paired_test([1.0, 3.0] * 30)
    assert low < 2 < high and p < .001


def test_holm_counts_the_whole_family():
    assert econ.holm([.02, .001, .012], 5) == pytest.approx([.06, .005, .048])


@pytest.mark.parametrize("seed", range(8))
def test_a_plain_second_ledger_agrees_with_the_shared_account(seed):
    """Random busy days, checked by a ledger that shares no code with ``allocate``: cash is
    never overdrawn, a sale only pays for a purchase once it has settled, one underlying is
    never held twice, and every refusal had its reason at that moment."""
    from stockanalyzer.data.schedule import settles
    from stockanalyzer.etf_links import EtfLink, related_held
    rng = np.random.default_rng(seed)
    follows = {"UP": "S", "DOWN": "S", "S": "S", "X": "X", "Y": "Y", "Z": "Z"}
    links = [EtfLink("UP", "S", 2.0), EtfLink("DOWN", "S", -2.0)]
    orders = []
    for n in range(160):
        day = pd.bdate_range("2026-10-12", periods=12)[rng.integers(12)]
        start = int(rng.integers(0, 70))
        t0 = pd.Timestamp(f"{day:%Y-%m-%d} 09:30", tz="America/New_York").timestamp()
        orders.append(dict(ticker=str(rng.choice(list(follows))), trader=f"b{rng.integers(4)}", day=str(day.date()),
                           entry=10.0, stop=9.0, target=12.0, shares=100.0, stake=float(rng.choice([800, 1000, 2000])),
                           fee_usd=5.0, net_usd=float(rng.normal(0, 40)), rank=0,
                           in_ts=t0 + 300 * start, out_ts=t0 + 300 * int(rng.integers(start, 77))))
    cash = 3000.0
    econ.allocate(orders, links, cash, related_held, settles)
    taken = [o for o in orders if not o["refused"]]
    assert 15 < len(taken) < len(orders) and len({o["refused"][:7] for o in orders}) > 3

    def spent(o):
        return o["stake"] + 2.5

    def money_before(when, others):
        return (cash - sum(spent(o) for o in others if o["in_ts"] <= when)
                + sum(spent(o) + o["net_usd"] for o in others if settles(o["out_ts"]) <= when))
    for o in taken:
        now = o["in_ts"]
        # everything bought up to and including this moment is paid for
        assert money_before(now, taken) >= -1e-6
        beside = [h for h in taken if h is not o and h["in_ts"] <= now < h["out_ts"] + 300]
        assert not [h for h in beside if follows[h["ticker"]] == follows[o["ticker"]]]
    for o in (x for x in orders if x["refused"]):
        now = o["in_ts"]
        beside = [h for h in taken if h["in_ts"] <= now < h["out_ts"] + 300]
        same = any(follows[h["ticker"]] == follows[o["ticker"]] for h in beside)
        assert same if "cash" not in o["refused"] else money_before(now, taken) < spent(o)
