from types import SimpleNamespace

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


def test_shared_account_reserves_commission_and_reuses_net_proceeds():
    from stockanalyzer.etf_links import EtfLink
    def trade(ticker, start, end, pnl):
        return dict(ticker=ticker, day="2026-12-01", trades=[
            dict(in_ts=start, **{"in": start, "out": end}, entry=20, shares=50, fee_usd=5, net_usd=pnl)])
    rows = [trade("A", "10:00", "10:30", -50), trade("B", "10:15", "10:25", 500),
            trade("C", "10:30", "11:00", 500)]
    view = ab.shared_account(rows, [EtfLink("A", "X", 2), EtfLink("B", "X", -2)], 1030, 9)
    assert (view["accepted"], view["refused"], view["net_after_data_usd"]) == (1, 2, -59)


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


def test_only_affected_dormant_variants_block_coverage(tmp_path):
    path = "stockanalyzer/setups/one.py"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text('VARIANTS = [Config("active"), Config("dormant")]')
    history = {"unobserved": ["dormant", "other"], "economics": {"active": {}}}
    static = [dict(path=path, functions=["signal (changed)"], sensitive=[])]
    assert algo_gate.affected_bots(static, history, tmp_path) == {"active", "dormant"}
