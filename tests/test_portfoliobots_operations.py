"""Portfolio bots in operation: holes in the data, restarts, the exchange rate and the daily
cash check. No synthetic execution: a stock without a bar is never bought or sold."""
from __future__ import annotations

import copy
import json

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import portfoliobots as pb
from stockanalyzer.portfoliobots import engine, rules
from stockanalyzer.ui import portfolio as page
from tests.test_portfoliobots import _bar, _fake_prices, _fresh, _no_div, _starts

NOW = pd.Timestamp("2026-12-23 12:00", tz="UTC")
START = "2026-11-02"


def run(bot, raw, now=NOW, st=None):
    st = copy.deepcopy(_starts(START)[bot]) if st is None else st
    done = engine.catch_up(bot, st, engine.Prices(raw), now)
    return st, done


def holdings(st):
    return {p["tk"]: p for _m, p in engine._held(st)}


def hole(raw, tk, day, how):
    day, df = pd.Timestamp(day), raw[tk]
    if how == "no bar":
        raw[tk] = df.drop(day)
    elif how == "no volume":
        df.loc[day, "volume"] = 0.0
    elif how == "impossible range":
        df.loc[day, "high"] = df.loc[day, "low"] / 2
    else:                                                       # two different bars for one day
        other = df.loc[[day]] * 1.5
        raw[tk] = pd.concat([df, other]).sort_index()


# --------------------------------------------------------------------------- one missing bar
@pytest.mark.parametrize("how", ["no bar", "no volume", "impossible range", "two bars"])
@pytest.mark.parametrize("bot", ["momentum_10", "momentum_3m"])
def test_one_missing_bar_holds_only_its_own_stock(bot, how):
    clean, days = run(bot, _fake_prices())
    held = [p for m, p in engine._held(clean) if m == "us" and p["buy_day"] < "2026-12-10"][0]["tk"]
    raw = _fake_prices()
    hole(raw, held, "2026-12-16", how)
    st, done = run(bot, raw)
    assert done == days and done[-1] == "2026-12-22"            # nobody else waited
    [event] = [e for e in st["events"]["2026-12-16"] if e["kind"] == "unpriced"]
    assert (event["tk"], event["since"]) == (held, "2026-12-15")
    assert event["last"] == raw[held].loc["2026-12-15", "close"]
    assert not [e for e in st["events"]["2026-12-16"] if e.get("tk") == held and e["kind"] != "unpriced"]
    assert "priced" not in holdings(st)[held]                   # priced again since
    assert rules.equity(st) == pytest.approx(rules.equity(clean), rel=1e-3)


def test_a_missing_bar_of_the_newest_day_is_waited_for():
    """It may still arrive. The other days are kept, and the late bar gives the same account."""
    raw = _fake_prices()
    full, days = run("momentum_10", raw)
    held = next(iter(holdings(full)))
    late = {**raw, held: raw[held].drop(pd.Timestamp("2026-12-22"))}
    st, done = run("momentum_10", late)
    assert done == days[:-1] and st["last_day"] == "2026-12-21"
    st, done = run("momentum_10", raw, st=st)
    assert done == ["2026-12-22"] and st == full


def test_without_the_benchmark_there_is_no_new_rebound_buy():
    raw = _fake_prices()
    raw["SPY"] = raw["SPY"].drop(pd.Timestamp("2026-12-16"))
    st, done = run("rebound_select_50", raw)
    assert "2026-12-16" in done and "spy" not in next(r for r in st["equity"] if r["day"] == "2026-12-16")
    raw["SPY"] = raw["SPY"].drop(pd.Timestamp("2026-12-22"))
    assert run("rebound_select_50", raw)[1][-1] == "2026-12-21"


def test_one_hole_does_not_hide_a_stock_from_the_signals():
    days = pd.bdate_range("2025-01-01", periods=260)
    raw = _fake_prices(end=str(days[-1].date()), n=260)
    tk = engine.universe("sp500")["ticker"].iloc[0]
    whole = engine.Prices({**raw}).frames("us")[tk]
    raw[tk] = raw[tk].drop(days[-60])
    holed = engine.Prices(raw).frames("us")[tk]
    assert holed["sma200"].iloc[-1] == pytest.approx(whole["sma200"].iloc[-1], rel=0.01)
    assert not holed.at[days[-60], "traded"] and holed["B_g3"].dtype == bool
    j = len(holed) - 1 - rules.LOOK                             # the look-back day itself is missing
    raw[tk] = raw[tk].drop(holed.index[j])
    ranked = [t for _x, t in rules.momentum_scores(engine.Prices(raw).frames("us"), days[-1])]
    assert tk in ranked


# --------------------------------------------------------------------------- orders without a bar
def rebound_position(**kw):
    return dict(tk="A", buy_day="2026-01-02", entry=100, shares=10, size=1000, stop=95, init_stop=95,
                hi_close=100, days=0, last=100) | kw


def test_a_stop_cannot_fill_on_a_day_without_a_trade():
    st = dict(_fresh(), positions=[rebound_position()])
    for day in ("2026-01-05", "2026-01-06"):
        [event] = rules.step_rebound(st, day, _bar(A=None), _no_div)
        assert (event["kind"], event["since"]) == ("unpriced", "2026-01-02") and st["closed"] == []
        st["last_day"] = day
    assert st["positions"][0]["days"] == 2
    bar = _bar(A=dict(open=80, high=82, low=79, close=81, atr=2))
    rules.step_rebound(st, "2026-01-07", bar, _no_div)
    assert (st["closed"][0]["sell_px"], st["closed"][0]["why"]) == (80, "opened below the stop")


def test_a_planned_buy_without_an_opening_price_returns_the_money():
    st = dict(_fresh(cash=0.0), plan=[dict(tk="A", size=5_000.0, atr=2.0, signal_day="2026-01-02")])
    [event] = rules.step_rebound(st, "2026-01-05", _bar(A=None), _no_div)
    assert event["kind"] == "skip" and st["cash"] == 5_000 and st["positions"] == st["plan"] == []


def test_a_planned_sale_waits_for_the_stock_to_trade():
    st = dict(_fresh(cash=0.0), mom_plan=dict(day="2026-01-02", sell=["OUT", "BYE"], buy=["IN", "NOPE"], why={}))
    st["positions"] = [dict(tk=t, buy_day="2025-12-01", entry=10, shares=100, size=1000, last=10)
                       for t in ("OUT", "BYE", "KEEP")]
    flat = dict(open=20, close=20)
    ev = rules.step_momentum(st, "2026-01-05", _bar(OUT=None, NOPE=None, BYE=flat, IN=flat, KEEP=flat), _no_div)
    assert sorted((e["kind"], e["tk"]) for e in ev) == [
        ("buy", "IN"), ("sell", "BYE"), ("skip", "NOPE"), ("unpriced", "OUT")]
    assert st["mom_plan"]["sell"] == ["OUT"] and st["mom_plan"]["buy"] == []
    st["last_day"] = "2026-01-05"
    ev = rules.step_momentum(st, "2026-01-06", _bar(OUT=flat, IN=flat, KEEP=flat), _no_div)
    assert [e["kind"] for e in ev] == ["sell", "topup", "topup"] and st["mom_plan"] is None
    assert {p["tk"] for p in st["positions"]} == {"KEEP", "IN"}


def test_a_market_part_finishes_its_reset_when_the_last_sale_is_possible():
    def pos(tk, usd):
        return dict(tk=tk, buy_day="2026-11-16", entry=10, shares=usd / 10, size=usd, last=10, last_usd=10)
    st = dict(start_cash=9e4, cash=0.0, closed=[], parts={
        "us": dict(positions=[pos("OUT", 10_000), pos("KEEP", 20_000)], last_day="2026-11-30",
                   mom_plan=dict(day="2026-11-30", sell=["OUT"], buy=["IN"], why={})),
        "ta": dict(positions=[pos("T", 30_000)], mom_plan=None, last_day="2026-11-30"),
        "sp400": dict(positions=[pos("M", 30_000)], mom_plan=None, last_day="2026-11-30")})
    flat, part = dict(open=10, close=10), st["parts"]["us"]

    def step(day, **bars):
        before = rules.money(st)
        ev = rules.step_part(st, "us", day, _bar(**bars), _no_div, lambda x: x)
        rules.reconcile(st, before, ev)
        part["last_day"] = day
        return [(e["kind"], e["tk"]) for e in ev]

    assert ("sell", "OUT") not in step("2026-12-01", OUT=None, KEEP=flat, IN=flat)
    assert part["mom_plan"]["sell"] == ["OUT"]
    assert rules.part_value(part) == pytest.approx(30_000, abs=20)      # the stuck stock counts
    assert step("2026-12-02", OUT=None, KEEP=flat, IN=flat) == [("unpriced", "OUT")]   # no daily reset
    assert step("2026-12-03", OUT=flat, KEEP=flat, IN=flat)[0] == ("sell", "OUT")
    assert part["mom_plan"] is None and st["cash"] >= 0
    # The sale and replacement of roughly 2,000 shares each cost about $20. A fraction of a
    # share is charged as a whole one.
    assert rules.part_value(part) == pytest.approx(29_960.03, abs=0.005)


def test_a_split_on_a_day_without_a_bar_is_still_found():
    raw = _fake_prices()
    tk = engine.universe("sp500")["ticker"].iloc[0]
    close = raw[tk].loc["2026-12-15", "close"]
    st = dict(_fresh(day="2026-12-16"), positions=[rebound_position(
        tk=tk, entry=close * 4, last=close * 4, stop=close * 3.6, init_stop=close * 3.6,
        hi_close=close * 4, priced="2026-12-15")])
    raw[tk]["split"] = 0.0
    raw[tk].loc["2026-12-16", "split"] = 4.0
    raw[tk].loc["2026-12-16", ["open", "high", "low", "close"]] = np.nan
    assert engine.apply_splits(st, engine.Prices(raw)) == [f"{tk} x4"]
    assert st["positions"][0]["shares"] == 40 and st["positions"][0]["last"] == pytest.approx(close)


# --------------------------------------------------------------------------- restarts
@pytest.mark.parametrize("bot", list(pb.BOTS))
def test_a_restart_after_every_day_changes_nothing(bot):
    """Stored and read again (JSON, as in the database) after each day, or run in one go."""
    raw = _fake_prices()
    whole, days = run(bot, raw)
    st, done = None, []
    for day in days:
        st, new = run(bot, raw, now=pd.Timestamp(f"{day} 23:30", tz="UTC"), st=st)
        assert new == [day]
        done += new
        st = json.loads(json.dumps(st))
    assert done == days and st == json.loads(json.dumps(whole))
    assert run(bot, raw, st=st)[1] == []                        # nothing is ever done twice


def test_a_crash_before_saving_loses_only_the_unsaved_run(book_db, monkeypatch):
    starts = _starts(START)
    monkeypatch.setattr(pb, "seed_state", lambda bot: copy.deepcopy(starts[bot]))
    raw = _fake_prices()
    with monkeypatch.context() as m:
        real, saved = pb._REPOSITORY.save, []

        def crash_on_the_second(bot, **kw):
            if saved:
                raise RuntimeError("power cut")
            saved.append(bot)
            return real(bot, **kw)

        m.setattr(pb._REPOSITORY, "save", crash_on_the_second)
        with pytest.raises(RuntimeError):
            pb.run_once(NOW, loader=lambda tks: raw)
    assert [a["bot"] for a in pb.accounts()] == saved
    pb.run_once(NOW, loader=lambda tks: raw)
    assert {a["bot"]: json.loads(json.dumps(run(a["bot"], raw)[0]["equity"])) for a in pb.accounts()} == {
        a["bot"]: a["state"]["equity"] for a in pb.accounts()}


# --------------------------------------------------------------------------- the exchange rate
def test_the_move_to_the_daily_rate_is_booked_as_a_currency_step():
    raw = _fake_prices()
    st = copy.deepcopy(_starts(START)["momentum_3m"])
    tk = engine.universe("ta125")["ticker"].iloc[0]
    price = float(raw[tk].loc["2026-11-02", "close"])
    st["cash"] = 70_000.0
    st["parts"]["ta"].update(need_pick=False, pick_for="2026-11", positions=[dict(
        tk=tk, buy_day="2026-10-01", entry=price, shares=30_000 / (price / 100 / 3.0), size=30_000.0,
        last=price, last_usd=price / 100 / 3.0)])
    st["fx0"] = 3.0                                             # the old fixed rate; the day's is 3.2
    st, _ = run("momentum_3m", raw, now=pd.Timestamp("2026-11-04 23:30", tz="UTC"), st=st)
    step = st["fx_step"]
    assert (step["old"], step["new"]) == (3.0, 3.2)
    assert step["amount"] == pytest.approx(30_000 * (3.0 / 3.2 - 1))
    assert [e["kind"] for ev in st["events"].values() for e in ev].count("fx") == 1     # once
    [line] = page.note_lines(st)
    assert "3.0000 to 3.2000" in line and "-$1,875" in line and "not a trading result" in line


def test_an_account_that_starts_on_the_daily_rate_has_no_currency_step():
    st, _ = run("momentum_3m", _fake_prices())
    assert "fx_step" not in st and st["last_fx"]["rate"] == pytest.approx(3.2)
    assert page.note_lines(st) == []


# --------------------------------------------------------------------------- the daily cash check
@pytest.mark.parametrize("bot", list(pb.BOTS))
def test_every_day_reconciles_to_the_cent(bot, monkeypatch):
    seen = []
    real = rules.reconcile
    monkeypatch.setattr(rules, "reconcile", lambda st, before, ev: seen.append(len(ev)) or real(st, before, ev))
    st, days = run(bot, _fake_prices())
    assert len(seen) == len(days) and (bot == "rebound_select_50" or sum(seen) >= 10)
    row = st["equity"][-1]
    held = sum(p["shares"] * p.get("last_usd", p["last"]) for p in holdings(st).values())
    assert row["equity"] == pytest.approx(row["cash"] + held + sum(q["size"] for q in st.get("plan", [])))


def test_a_rebound_round_trip_reconciles_and_a_missing_dollar_does_not():
    st = _fresh()
    days = [("2026-01-05", dict(open=100, high=104, low=99, close=103, atr=2.0), 0.0),
            ("2026-01-06", dict(open=101, high=102, low=98, close=99, atr=2.0), 0.5),      # dividend
            ("2026-01-07", dict(open=90, high=91, low=88, close=89, atr=2.0), 0.0)]        # gap stop
    before = rules.money(st)
    rules.plan_rebound(st, "2026-01-02", [dict(tk="A", rank=-0.02, atr=2.0)], conc=0.5)
    rules.reconcile(st, before, [])                             # money set aside is still money
    kinds = []
    for day, bar, cash in days:
        before = rules.money(st)
        ev = rules.step_rebound(st, day, _bar(A=bar), lambda tk, cash=cash: cash)
        rules.reconcile(st, before, ev)
        kinds += [e["kind"] for e in ev if e["kind"] != "stop_up"]
        with pytest.raises(ValueError, match="does not reconcile"):
            rules.reconcile(st, before + 1, ev)
    assert kinds == ["buy", "dividend", "sell"]
    assert st["cash"] == pytest.approx(100_000 + st["closed"][0]["pnl"] + 0.5 * (50_000 - 2.5) / 100)


def test_unexplained_money_stops_the_account_and_stores_nothing(book_db, monkeypatch):
    starts = _starts(START)
    monkeypatch.setattr(pb, "seed_state", lambda bot: copy.deepcopy(starts[bot]))
    real = rules.step_momentum

    def leak(st, *a):
        ev = real(st, *a)
        st["cash"] += 1.0
        return ev

    monkeypatch.setattr(rules, "step_momentum", leak)
    done = pb.run_once(NOW, loader=lambda tks: _fake_prices())
    assert done["momentum_10"] == [] and done["momentum_3m"]
    assert "momentum_10" not in {a["bot"] for a in pb.accounts()}


def test_the_page_says_which_price_is_old():
    st = dict(_fresh(), positions=[rebound_position(priced="2026-01-02")])
    assert page.note_lines(st) == ["A did not trade: counted at its price of 2026-01-02, and its orders wait."]
    assert page.note_lines(pb.seed_state("rebound_select_50")) == []
