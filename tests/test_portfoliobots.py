"""Long-term portfolio bots: rules, catch-up, storage, the bundled histories and the page."""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from stockanalyzer import portfoliobots as pb
from stockanalyzer.portfoliobots import engine, rules
from stockanalyzer.ui import portfolio as page


# ----------------------------------------------------------------------------- helpers
def _bar(**prices):
    return lambda tk: prices[tk]


def _no_div(_tk):
    return 0.0


def _fresh(cash=100_000.0, day="2026-01-02"):
    return dict(start_cash=cash, cash=cash, positions=[], plan=[], closed=[], last_day=day,
                start_day=day, equity=[])


@pytest.fixture
def no_cap(monkeypatch):
    """For the tests of how the money is split, on accounts larger than today's."""
    monkeypatch.setattr(rules, "MAX_ENTRY_USD", float("inf"))


def _frame(days, close, seed=0):
    rng = np.random.default_rng(seed)
    c = np.asarray(close, float)
    o = c * (1 + rng.normal(0, 0.002, len(c)))
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.01, "low": np.minimum(o, c) * 0.99,
                         "close": c, "volume": 1e6, "dividend": 0.0}, index=days)


# ----------------------------------------------------------------------------- rebound rules
def test_rebound_plan_splits_the_cash_and_caps_each_pick(no_cap):
    st = _fresh()
    rules.plan_rebound(st, "2026-01-02", [dict(tk="A", rank=-0.02, atr=1.0)], conc=0.5)
    assert [q["size"] for q in st["plan"]] == [50_000.0]          # one pick: capped at 50%
    st = _fresh()
    cands = [dict(tk=t, rank=r, atr=1.0) for t, r in (("A", -0.03), ("B", -0.01), ("C", -0.02), ("D", -0.04))]
    rules.plan_rebound(st, "2026-01-02", cands, conc=0.5)
    assert [q["tk"] for q in st["plan"]] == ["B", "C", "A", "D"]   # calmest first
    assert all(q["size"] == 25_000.0 for q in st["plan"])
    assert st["cash"] == 0.0
    assert rules.equity(st) == 100_000.0                          # planned cash still counts


def test_rebound_buys_at_the_open_then_trails_and_stops():
    st = _fresh()
    st["plan"] = [dict(tk="A", size=10_000.0, atr=2.0, signal_day="2026-01-02", rank=-0.02)]
    st["cash"] = 90_000.0
    ev = rules.step_rebound(st, "2026-01-05", _bar(A=dict(open=100, high=104, low=99, close=103, atr=2.0)), _no_div)
    p = st["positions"][0]
    assert [e["kind"] for e in ev][:1] == ["buy"]
    assert p["entry"] == 100 and p["shares"] == pytest.approx(99.975) and p["init_stop"] == 96   # 2 ATR under the entry
    assert p["stop"] == 97                                        # trailing: 103 - 3 ATR
    rules.step_rebound(st, "2026-01-06", _bar(A=dict(open=98, high=99, low=95, close=96, atr=2.0)), _no_div)
    assert st["positions"] == []
    t = st["closed"][0]
    assert t["sell_px"] == 97 and t["why"] == "trailing stop hit"
    # $2.50 out of the $10,000 buys 99.975 shares; $2.50 more goes on the sale
    assert t["pnl"] == pytest.approx(99.975 * 97 - 2.5 - 10_000)
    assert st["cash"] == pytest.approx(100_000 + t["pnl"])


def test_rebound_gap_below_the_stop_sells_at_the_open_and_time_limit_at_the_close():
    st = _fresh()
    st["positions"] = [dict(tk="A", buy_day="2026-01-05", entry=100, shares=10, size=1000, stop=95,
                            init_stop=95, hi_close=100, days=0, last=100)]
    rules.step_rebound(st, "2026-01-06", _bar(A=dict(open=90, high=91, low=89, close=90, atr=1)), _no_div)
    assert st["closed"][0]["sell_px"] == 90 and st["closed"][0]["why"] == "opened below the stop"
    st = _fresh()
    st["positions"] = [dict(tk="A", buy_day="2026-01-05", entry=100, shares=10, size=1000, stop=50,
                            init_stop=50, hi_close=100, days=rules.MAX_DAYS - 1, last=100)]
    rules.step_rebound(st, "2026-02-03", _bar(A=dict(open=101, high=103, low=100, close=102, atr=1)), _no_div)
    assert st["closed"][0]["sell_px"] == 102 and "20-day limit" in st["closed"][0]["why"]


def test_rebound_signal_needs_the_gap_the_up_close_and_all_three_grade_points():
    days = pd.bdate_range("2025-01-01", periods=260)
    close = np.r_[np.full(230, 100.0), np.full(30, 70.0)]            # 30% under its 200d average
    df = _frame(days, close)
    df.loc[days[-1], ["open", "close", "high", "low"]] = [72.0, 74.0, 74.5, 71.5]   # gap +2.9%, up close
    df.loc[days[-1], "volume"] = 5e5                                 # quiet volume
    spy = _frame(days, np.linspace(100, 101, len(days)))
    out = rules.indicators(df.copy(), rules.spy_r20(spy))
    assert out["B_g3"].iloc[-1]
    loud = df.copy()
    loud.loc[days[-1], "volume"] = 5e6
    assert not rules.indicators(loud, rules.spy_r20(spy))["B_g3"].iloc[-1]


# ----------------------------------------------------------------------------- momentum rules
def test_momentum_repicks_at_the_month_end_and_trades_at_the_next_open(no_cap):
    st = dict(_fresh(), pick_for="2026-11", mom_plan=None)
    st["positions"] = [dict(tk="OLD", buy_day="2026-11-02", entry=10, shares=1000, size=10_000, last=10)]
    st["cash"] = 0.0
    ranked = [(0.9, "NEW"), (0.5, "KEEP")]
    rules.momentum_repick(st, pd.Timestamp("2026-12-30"), ranked, top=2)
    assert st["mom_plan"] is None                                  # not the last close of the month
    rules.momentum_repick(st, pd.Timestamp("2026-12-31"), ranked, top=2)
    assert st["mom_plan"]["sell"] == ["OLD"] and st["mom_plan"]["buy"] == ["NEW", "KEEP"]
    assert st["pick_for"] == "2026-12"
    rules.step_momentum(st, "2027-01-04", _bar(OLD=dict(open=12, close=12), NEW=dict(open=5, close=6),
                                               KEEP=dict(open=10, close=10)), _no_div)
    assert [p["tk"] for p in st["positions"]] == ["NEW", "KEEP"]
    proceeds = 1000 * 12 - 2.5
    assert st["positions"][0]["size"] == pytest.approx(proceeds / 2)
    assert st["cash"] == pytest.approx(0.0)
    assert rules.equity(st) == pytest.approx((proceeds / 2 - 2.5) * 6 / 5 + proceeds / 2 - 2.5)


def test_a_top_up_pays_one_fee():
    st = _fresh()
    st["positions"] = [dict(tk="A", buy_day="2026-01-02", entry=10, shares=100, size=1000, last=10)]
    st["cash"] = 202.5
    rules.step_momentum(st, "2026-01-05", _bar(A=dict(open=20, close=20)), _no_div)
    p = st["positions"][0]
    assert p["shares"] == pytest.approx(110) and p["size"] == pytest.approx(1202.5)
    assert p["entry"] == pytest.approx((1000 + 200) / 110)         # prices only, no fee in it


@pytest.mark.parametrize("cash, buys", [(249.0, False), (250.0, True)])
def test_fees_never_take_more_than_2_percent_of_an_entry(cash, buys):
    assert 2 * rules.ORDER_FEE / rules.MIN_BUY == rules.ORDER_FEE / rules.MIN_ADJUST == 0.02
    st = dict(_fresh(cash=cash), mom_plan=dict(day="2026-01-02", sell=[], buy=["A"], why={}))
    rules.step_momentum(st, "2026-01-05", _bar(A=dict(open=20, close=20)), _no_div)
    assert bool(st["positions"]) == buys and st["cash"] == (0.0 if buys else cash)
    st = _fresh(cash=cash)
    rules.plan_rebound(st, "2026-01-02", [dict(tk="A", rank=-0.02, atr=2.0)], conc=1.0)
    assert bool(st["plan"]) == buys and st["skipped"] == ([] if buys else ["A"])


def test_a_small_top_up_waits_for_more_cash():
    st = _fresh(cash=124.0)
    st["positions"] = [dict(tk="A", buy_day="2026-01-02", entry=10, shares=100, size=1000, last=10)]
    rules.step_momentum(st, "2026-01-05", _bar(A=dict(open=20, close=20)), _no_div)
    assert st["positions"][0]["shares"] == 100 and st["cash"] == 124.0


def test_three_markets_skip_small_trims_and_never_overspend(no_cap):
    def held(tk, usd):
        return dict(tk=tk, buy_day="2026-01-02", entry=1.0, shares=usd, size=usd, last=1.0, last_usd=1.0)

    # the stayers are each about $100 over their share: no trim, so less is left for the newcomer
    us = dict(positions=[held(f"S{i}", 3_800.0) for i in range(9)],
              mom_plan=dict(day="2026-01-02", sell=[], buy=["N"], why={}))
    st = dict(start_cash=100_000.0, cash=300.0, closed=[], parts=dict(
        us=us, ta=dict(positions=[held("T", 33_000.0)]), sp400=dict(positions=[held("M", 33_000.0)])))
    before = rules.equity(st)
    names = {f"S{i}": dict(open=1.0, close=1.0) for i in range(9)}
    rules.step_part(st, "us", "2026-01-05", _bar(**names, N=dict(open=1.0, close=1.0)), _no_div, lambda x: x)
    assert st["cash"] >= 0
    assert all(p["size"] >= rules.MIN_BUY for p in us["positions"])
    assert rules.equity(st) == pytest.approx(before, abs=2.5 * 10)


def test_no_entry_takes_more_than_the_cap_and_the_rest_waits_as_cash():
    st = _fresh(cash=10_000.0)
    rules.plan_rebound(st, "2026-01-02", [dict(tk="A", rank=-0.02, atr=1.0)], conc=0.5)
    assert st["plan"][0]["size"] == 2_000.0 and st["cash"] == 8_000.0
    # momentum: a newcomer is capped, then topped up to the cap only
    flat = _bar(A=dict(open=10, close=10), B=dict(open=10, close=10))
    st = dict(_fresh(cash=10_000.0), mom_plan=dict(day="2026-01-02", sell=[], buy=["A"], why={}))
    rules.step_momentum(st, "2026-01-05", flat, _no_div)
    assert st["positions"][0]["size"] == 2_000.0 and st["cash"] == 8_000.0
    st["positions"].append(dict(tk="B", buy_day="2026-01-02", entry=10, shares=150, size=1_500.0, last=10))
    rules.step_momentum(st, "2026-01-06", flat, _no_div)
    assert [p["size"] for p in st["positions"]] == [2_000.0, 2_000.0] and st["cash"] == 7_500.0
    ev = rules.step_momentum(st, "2026-01-07", flat, _no_div)
    assert ev == [] and st["cash"] == 7_500.0


def test_three_markets_caps_the_newcomer_and_the_top_up():
    pos = [dict(tk="KEEP", buy_day="2026-01-02", entry=10, shares=190, size=1_900.0, last=10, last_usd=10)]
    st = dict(start_cash=10_000.0, cash=8_100.0, closed=[], parts=dict(
        us=dict(positions=pos, mom_plan=dict(day="d", sell=[], buy=["IN"], why={})),
        ta=dict(positions=[]), sp400=dict(positions=[])))
    flat = dict(open=10, close=10)
    rules.step_part(st, "us", "2026-01-05", _bar(KEEP=flat, IN=flat), _no_div, lambda x: x)
    size = {p["tk"]: p["size"] for p in st["parts"]["us"]["positions"]}
    assert size["KEEP"] == 1_900.0 and rules.MIN_BUY <= size["IN"] <= 2_000.0
    st["parts"]["us"].update(positions=[], mom_plan=dict(day="d", sell=[], buy=["IN"], why={}))
    st["cash"] = 10_000.0
    rules.step_part(st, "us", "2026-01-06", _bar(IN=flat), _no_div, lambda x: x)
    assert st["parts"]["us"]["positions"][0]["size"] == 2_000.0 and st["cash"] == 8_000.0


@pytest.mark.parametrize("bot", list(pb.BOTS))
def test_resize_scales_the_money_and_keeps_every_return(bot):
    old, st = pb.seed_state(bot), pb.seed_state(bot)
    rules.resize(st, 10_000.0)
    assert st["start_cash"] == 10_000.0
    assert rules.equity(st) == pytest.approx(rules.equity(old) / 10)
    assert st["equity"][-1]["equity"] == pytest.approx(rules.equity(st))
    pd.testing.assert_frame_equal(page.equity_frame(st), page.equity_frame(old))
    assert [r["Result"] for r in page.sold_rows(st)] == [r["Result"] for r in page.sold_rows(old)]
    assert page.holding_rows(st) == page.holding_rows(old)           # prices and shares of the account
    assert [t["pnl"] for t in st["closed"]] == pytest.approx([t["pnl"] / 10 for t in old["closed"]])
    for a, b in zip(old["equity"], st["equity"]):                    # prices and counts untouched
        assert (a.get("spy"), a.get("positions")) == (b.get("spy"), b.get("positions"))


def test_the_next_run_scales_a_stored_account_once_even_without_a_new_day(book_db, monkeypatch):
    starts = _starts("2026-12-22")
    monkeypatch.setattr(pb, "seed_state", lambda bot: copy.deepcopy(starts[bot]))
    for bot, st in starts.items():
        pb.import_state(bot, st)
    now = pd.Timestamp("2026-12-23 12:00", tz="UTC")
    assert pb.due(now)
    raw = _fake_prices()
    assert all(d == [] for d in pb.run_once(now, loader=lambda tks: raw).values())
    assert [(a["state"]["start_cash"], a["state"]["cash"]) for a in pb.accounts()] == [(10_000.0, 10_000.0)] * 3
    assert not pb.due(now)


def test_momentum_scores_skip_stale_stocks_and_short_histories():
    days = pd.bdate_range("2025-01-01", periods=rules.LOOK + 5)
    fr = {"UP": _frame(days, np.linspace(10, 30, len(days))),
          "FLAT": _frame(days, np.linspace(10, 12, len(days))),
          "SHORT": _frame(days, np.linspace(10, 50, len(days))).iloc[-50:]}
    stale = _frame(days, np.linspace(10, 40, len(days)))
    stale.iloc[-6:] = stale.iloc[-6].to_numpy()                      # no trade in the last days:
    stale.loc[days[-6]:, ["open", "high", "low"]] = stale["close"].iloc[-6]   # flat bars, same close
    fr["STALE"] = stale
    got = [tk for _x, tk in rules.momentum_scores(fr, days[-1])]
    assert got == ["UP", "FLAT"]


def test_three_markets_resets_each_part_to_a_third(no_cap):
    st = dict(start_cash=90_000.0, cash=0.0, closed=[], fx0=3.0, parts={
        m: dict(positions=[dict(tk=f"{m}1", buy_day="2026-11-16", entry=10, shares=3000, size=30_000,
                                last=10, last_usd=10)], mom_plan=None, last_day="2026-11-30")
        for m in ("us", "sp400")})
    st["parts"]["ta"] = dict(positions=[dict(tk="ta1", buy_day="2026-11-16", entry=10, shares=1000, size=10_000,
                                             last=10, last_usd=10)], mom_plan=None, last_day="2026-11-30")
    st["parts"]["us"]["mom_plan"] = dict(day="2026-11-30", sell=["us1"], buy=["us2"], why={})
    rules.step_part(st, "us", "2026-12-01", _bar(us1=dict(open=10, close=10), us2=dict(open=20, close=20)),
                    _no_div, lambda x: x)
    total = rules.equity(st)
    assert total == pytest.approx(70_000.0 - 5)                    # one sale, one buy
    assert rules.part_value(st["parts"]["us"]) == pytest.approx((70_000 - 2.5) / 3 - 2.5)


def test_three_markets_charges_every_order_and_never_overdraws(no_cap):
    def account(cash, other):
        pos = [dict(tk=t, buy_day="2026-11-16", entry=10, shares=1000, size=10_000, last=10, last_usd=10)
               for t in ("KEEP1", "KEEP2", "OUT")]
        far = [dict(tk="X", buy_day="2026-11-16", entry=10, shares=other / 10, size=other, last=10, last_usd=10)]
        return dict(start_cash=90_000.0, cash=cash, closed=[], fx0=3.0, parts={
            "ta": dict(positions=pos, mom_plan=dict(day="d", sell=["OUT"], buy=["IN"], why={}), last_day="d"),
            "us": dict(positions=far, mom_plan=None, last_day="d"),
            "sp400": dict(positions=copy.deepcopy(far), mom_plan=None, last_day="d")})
    flat = dict(open=10, close=10)
    # stayers trimmed (small other parts), topped up (cash to spare), and no spare cash at all
    for cash, other, kind in ((0.0, 20_000, "trim"), (30_000.0, 30_000, "topup"), (0.0, 60_000, None)):
        st = account(cash, other)
        before = rules.equity(st)
        ev = rules.step_part(st, "ta", "2026-12-01", _bar(KEEP1=flat, KEEP2=flat, OUT=flat, IN=flat),
                             _no_div, lambda x: x)
        kinds = [e["kind"] for e in ev]
        assert kinds.count(kind) == (2 if kind else 0)
        assert rules.equity(st) == pytest.approx(before - 2.5 * len(ev))
        assert st["cash"] >= -1e-6


# ----------------------------------------------------------------------------- engine
def test_finished_days_wait_for_each_market_close():
    cal = pd.DatetimeIndex(["2026-12-21", "2026-12-22"])
    before = pd.Timestamp("2026-12-22 21:10", tz="UTC")             # 16:10 New York, 23:10 Israel
    after = pd.Timestamp("2026-12-22 21:25", tz="UTC")              # 16:25 New York
    assert engine.finished_days("us", cal, before)[-1] == pd.Timestamp("2026-12-21")
    assert engine.finished_days("us", cal, after)[-1] == pd.Timestamp("2026-12-22")
    early = pd.Timestamp("2026-12-22 15:30", tz="UTC")              # 17:30 Israel: Tel Aviv bar not final
    assert engine.finished_days("ta", cal, early)[-1] == pd.Timestamp("2026-12-21")
    assert engine.finished_days("ta", cal, early + pd.Timedelta(hours=1))[-1] == pd.Timestamp("2026-12-22")


def test_a_split_rescales_the_holding():
    days = pd.bdate_range("2026-12-01", periods=5)
    prices = engine.Prices({"SPY": _frame(days, np.full(5, 500.0)), "AAPL": _frame(days, np.full(5, 50.0)),
                            engine.TA_INDEX: _frame(days, np.full(5, 2000.0))})
    st = dict(_fresh(day=str(days[-1].date())), positions=[dict(
        tk="AAPL", buy_day="2026-12-01", entry=200.0, shares=10.0, size=2000.0, stop=180.0, init_stop=180.0,
        hi_close=200.0, last=200.0, days=3)])
    eq = rules.equity(st)
    assert engine.apply_splits(st, prices) == ["AAPL x4"]
    p = st["positions"][0]
    assert p["shares"] == 40 and p["entry"] == 50 and p["stop"] == 45
    assert rules.equity(st) == pytest.approx(eq)


def _fake_prices(end="2026-12-22", n=420):
    days = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(1)
    raw = {"SPY": _frame(days, 500 * np.cumprod(1 + rng.normal(0, 0.01, n)), 1),
           engine.TA_INDEX: _frame(days, 2000 * np.cumprod(1 + rng.normal(0, 0.01, n)), 2)}
    tickers = (engine.universe("sp500")["ticker"].tolist()[:15] + engine.universe("sp400")["ticker"].tolist()[:12]
               + engine.universe("ta125")["ticker"].tolist()[:12])
    for k, tk in enumerate(tickers):
        raw[tk] = _frame(days, 50 * np.cumprod(1 + rng.normal(0.0005 * (k % 5), 0.02, n)), k + 3)
    return raw


def _starts(day):
    """Each bot fresh, with $100,000 and nothing held, at the close of `day`."""
    base = dict(start_cash=1e5, cash=1e5, closed=[], events={}, start_day=day, last_day=day)
    return {
        "rebound_select_50": dict(copy.deepcopy(base), positions=[], plan=[], equity=[]),
        "momentum_10": dict(copy.deepcopy(base), positions=[], plan=[], equity=[], pick_for="2026-10",
                            mom_plan=None, need_pick=True),
        "momentum_3m": dict(copy.deepcopy(base), fx0=3.2, equity=[], parts={
            m: dict(positions=[], mom_plan=None, last_day=day, pick_for="2026-10", need_pick=True)
            for m in rules.MARKETS}),
    }


def test_run_once_catches_up_stores_and_is_idempotent(book_db, monkeypatch):
    starts = _starts("2026-11-02")
    monkeypatch.setattr(pb, "seed_state", lambda bot: copy.deepcopy(starts[bot]))
    raw = _fake_prices()
    now = pd.Timestamp("2026-12-23 12:00", tz="UTC")
    assert pb.due(now)
    done = pb.run_once(now, loader=lambda tks: raw)
    assert all(d[-1] == "2026-12-22" for d in done.values())
    accts = {a["bot"]: a for a in pb.accounts()}
    assert list(accts) == list(pb.BOTS)
    m10 = accts["momentum_10"]["state"]
    assert len(m10["positions"]) == 10 and m10["positions"][0]["buy_day"] == "2026-11-04"
    assert all(len(accts["momentum_3m"]["state"]["parts"][m]["positions"]) == 10 for m in rules.MARKETS)
    assert not pb.due(now)
    again = pb.run_once(now, loader=lambda tks: raw)
    assert all(d == [] for d in again.values())
    assert {a["bot"]: rules.equity(a["state"]) for a in pb.accounts()} == {
        b: rules.equity(a["state"]) for b, a in accts.items()}


def test_run_once_leaves_an_account_alone_when_a_held_stock_has_no_prices(book_db, monkeypatch):
    starts = _starts("2026-11-02")
    starts["momentum_10"]["positions"] = [dict(tk="GONE", buy_day="2026-10-01", entry=10, shares=10,
                                               size=100, last=10)]
    monkeypatch.setattr(pb, "seed_state", lambda bot: copy.deepcopy(starts[bot]))
    done = pb.run_once(pd.Timestamp("2026-12-23 12:00", tz="UTC"), loader=lambda tks: _fake_prices())
    assert done["momentum_10"] == [] and done["rebound_select_50"]
    assert "momentum_10" not in {a["bot"] for a in pb.accounts()}


def test_import_replaces_an_account(book_db):
    st = pb.seed_state("momentum_10")
    pb.import_state("momentum_10", st)
    assert pb.accounts()[0]["state"] == st
    with pytest.raises(ValueError):
        pb.import_state("nope", st)


# ----------------------------------------------------------------------------- bundled histories
@pytest.mark.parametrize("bot", list(pb.BOTS))
def test_bundled_history_is_consistent(bot):
    st = pb.seed_state(bot)
    assert st["equity"][-1]["day"] == st["last_day"]
    assert rules.equity(st) == pytest.approx(st["equity"][-1]["equity"], rel=1e-9)
    assert st["start_cash"] == 100_000
    tickers = set(engine.all_tickers())
    held = [p["tk"] for _m, p in engine._held(st)]
    assert held and set(held) <= tickers


def test_page_helpers_read_the_bundled_histories():
    accounts = [dict(bot=b, name=c["name"], last_day=pb.seed_state(b)["last_day"], state=pb.seed_state(b))
                for b, c in pb.BOTS.items()]
    rows = page.summary_rows(accounts)
    assert [r["Bot"] for r in rows] == ["Rebound Select 50", "Momentum 10", "Momentum 3 Markets"]
    assert all(r["SPY same period"] != "—" for r in rows)
    for a in accounts:
        assert page.holding_rows(a["state"])
        assert not page.equity_frame(a["state"]).empty
    assert page.max_drop([100, 120, 90, 130]) == pytest.approx(-25.0)


def test_compose_runs_the_portfolio_bots_worker():
    compose = yaml.safe_load(Path("compose.yaml").read_text())
    svc = compose["services"]["portfolio-bots"]
    assert svc["image"] == compose["services"]["app"]["image"]
    assert svc["command"] == ["python", "-m", "stockanalyzer.portfoliobots", "loop"]
    assert "ports" not in svc and svc["read_only"] is True
    assert svc["depends_on"]["app"]["condition"] == "service_healthy"
    assert svc["environment"]["XDG_CACHE_HOME"].startswith("/tmp/")
    assert "!stockanalyzer/portfoliobots/seed/*.json" in Path(".dockerignore").read_text()


def test_the_loop_keeps_its_container_healthy(tmp_path, monkeypatch):
    """Runs the check from compose.yaml itself against the file the real loop writes."""
    import os
    import subprocess
    import sys
    import threading
    import time

    from stockanalyzer.portfoliobots import __main__ as worker

    svc = yaml.safe_load(Path("compose.yaml").read_text())["services"]["portfolio-bots"]
    beat = tmp_path / "beat"
    _, _, flag, code = svc["healthcheck"]["test"]
    code = code.replace(svc["environment"]["PORTFOLIO_BOTS_HEARTBEAT"], beat.as_posix())
    assert beat.as_posix() in code

    def healthy():
        return subprocess.run([sys.executable, flag, code], capture_output=True).returncode == 0

    assert not healthy()                                    # never started
    seen = []

    class OneRound(threading.Event):
        def wait(self, timeout=None):
            seen.append(timeout)
            self.set()

    def broken():
        raise RuntimeError("no database")

    monkeypatch.setenv("PORTFOLIO_BOTS_HEARTBEAT", str(beat))
    with monkeypatch.context() as m:                        # subprocess needs the real Event
        m.setattr(worker.threading, "Event", OneRound)
        m.setattr(worker.signal, "signal", lambda *a: None)
        m.setattr(worker.pb, "due", broken)
        assert worker.loop() == 0
    assert healthy()
    assert os.path.getmtime(beat) > time.time() + seen[0]   # still good for the whole wait
    os.utime(beat, (time.time() - 1, time.time() - 1))
    assert not healthy()                                    # stuck
