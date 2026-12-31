"""What the app's own trading functions do, called directly: no price or phase means no entry,
the higher trend is the worker's, a print is marked before it is managed before it may enter,
and closing by hand needs a price only for shares. The page is a stand-in, the book is real."""
import time
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pandas as pd
import pytest

import app
from stockanalyzer import radar_worker as worker, setup_bots, swingwatch, virtualbook
from stockanalyzer.analysis import asof
from stockanalyzer.analysis.signals import Direction
from stockanalyzer.data.schema import Print, Timeframe
from stockanalyzer.db.repositories import trades
from stockanalyzer.setups import reversal

NOW = pd.Timestamp("2026-12-23 11:07", tz="America/New_York")
SEEN = NOW.timestamp() - 2


class State(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None

    __setattr__ = dict.__setitem__


def fake_page(monkeypatch, owner):
    """``st`` as far as the trading code needs it, and one frozen clock for app and book."""
    st = MagicMock()
    st.session_state = State(auth_user_id=owner)
    st.columns.side_effect = lambda spec, **_: [
        MagicMock() for _ in range(spec if isinstance(spec, int) else len(spec))]
    st.fragment = lambda **_: (lambda fn: fn)
    monkeypatch.setattr(app, "st", st)
    clock = NS(time=NOW.timestamp, strftime=time.strftime, localtime=time.localtime)
    monkeypatch.setattr(virtualbook, "time", clock)
    monkeypatch.setattr(trades, "time", clock)
    monkeypatch.setattr(app.session, "now_et", lambda: NOW)
    for module in (app, worker):
        monkeypatch.setattr(module, "_plan_snapshot", lambda *a, **k: {"setup": "pullback"})
    return st


def a_plan(**kw):
    return NS(**{**dict(
        score=75, score_label="good", kind="immediate", setup="pullback", entry=100.0, stop=92.0,
        target1=110.0, rr=2.0, trigger=None, guidance="buy", actionable=True, go=True,
        emerging=None, daily_atr_pct=3.0, light="go"), **kw})


def a_result(price=97.0, seen=SEEN, reports=None):
    return NS(reports=reports or {"none": object()},
              quote=NS(price=price, observed_ts=seen, source="finnhub", prev_close=100.0))


def radar(monkeypatch, result, plan):
    """The radar of the app and of the worker, both looking at ``result`` and ``plan``."""
    monkeypatch.setattr(app, "_run_quiet", lambda tk: result)
    monkeypatch.setattr(app, "_radar_plan", lambda res, sentiment=None: plan)
    monkeypatch.setattr(app, "_quiet_sentiment", lambda tk: None)
    monkeypatch.setattr(app, "_opening_range", lambda tk, res: None)
    monkeypatch.setattr(app, "_radar_card", lambda *a, **k: None)
    monkeypatch.setattr(worker, "build_radar_plan", lambda res: plan)
    monkeypatch.setattr(worker, "opening_range", lambda res, when: None)
    monkeypatch.setattr(swingwatch, "claim_notice", lambda *a, **k: None)
    for module in (app, worker):
        monkeypatch.setattr(module, "build_day_card", lambda *a, **k: None)


@pytest.fixture()
def page(owner, monkeypatch):
    return fake_page(monkeypatch, owner)


def book(owner):
    return virtualbook.load(user_id=owner)


# --------------------------------------------------------------------------- no price, no phase
@pytest.mark.parametrize("price, phase", [
    (None, "regular"), (None, None), (0.0, "regular"), (Print(97.0, SEEN), None),
    (Print(97.0, SEEN), "opening_range"), (Print(97.0, SEEN), "premarket"),
    (Print(97.0, SEEN), "closed")])
def test_no_swing_or_gap_bot_enters_without_a_price_and_the_session(
        owner, page, monkeypatch, price, phase):
    gap = []
    monkeypatch.setattr(app, "_run_gap_bots", lambda *a: gap.append(a))
    app._run_bots("AAA", a_plan(), price=price, phase=phase)
    assert book(owner) == [] and gap == []


def test_a_swing_bot_fills_at_the_current_price_not_at_the_plans(owner, page):
    app._run_bots("AAA", a_plan(), price=Print(97.0, SEEN), phase="regular")
    [row] = book(owner)
    assert (row["trader"], row["entry"], row["last_mark_ts"]) == ("bot-GO", 97.0, SEEN)


@pytest.mark.parametrize("phase, entries", [
    (None, 0), ("premarket", 0), ("opening_range", 0), ("closed", 0), ("regular", 1)])
def test_reversal_bots_need_the_session(owner, page, monkeypatch, phase, entries):
    monkeypatch.setattr(app, "build_day_card", lambda *a, **k: object())
    monkeypatch.setattr(app, "_intraday_frame", lambda reports: None)
    monkeypatch.setattr(app, "_reversal_snapshot", lambda dec: {"setup": "reversal_support"})
    monkeypatch.setattr(reversal, "REVERSAL_VARIANTS", reversal.REVERSAL_VARIANTS[:1])
    monkeypatch.setattr(reversal, "reversal_signal", lambda *a: NS(
        fired=True, variant=a[-1].name, entry=97.0, stop=92.0, target=110.0))
    app._run_reversal_bots("AAA", a_result(), Print(97.0, SEEN), phase)
    assert len(book(owner)) == entries
    assert len(page.session_state["radar_reversals"]["AAA"]) == entries


@pytest.mark.parametrize("phase, read", [
    (None, []), ("premarket", []), ("closed", []), ("opening_range", [True]), ("regular", [False])])
def test_setup_bots_need_the_session(owner, page, monkeypatch, phase, read):
    seen = []
    monkeypatch.setattr(setup_bots, "live_context", lambda *a, **k: object())
    monkeypatch.setattr(setup_bots, "reference", lambda *a: {})
    monkeypatch.setattr(setup_bots, "decisions",
                        lambda ctx, opening_range: seen.append(opening_range) or [])
    day = NS(df=pd.DataFrame({"close": [97.0]}))
    app._run_setup_bots("AAA", a_result(reports={Timeframe.D1: day}), phase)
    assert seen == read


@pytest.mark.parametrize("age, source, price", [
    (59, "finnhub", 97.0), (60, "finnhub", None), (299, "derived", 97.0), (300, "derived", None),
    (None, "finnhub", None)])
def test_the_portfolio_reads_only_a_fresh_quote(owner, page, monkeypatch, age, source, price):
    result = a_result(seen=None if age is None else NOW.timestamp() - age)
    result.quote.source = source
    monkeypatch.setattr(app, "_run_quiet", lambda tk: result)
    got = app._quiet_price("AAA")
    assert got == price
    assert price is None or got.observed_ts == NOW.timestamp() - age


def test_the_portfolio_has_no_price_when_the_analysis_failed(owner, page, monkeypatch):
    monkeypatch.setattr(app, "_run_quiet", MagicMock(side_effect=RuntimeError("no data")))
    assert app._quiet_price("AAA") is None


# --------------------------------------------------------------------------- the higher trend
@pytest.mark.parametrize("have, expected", [
    ({"D5": "BULL", "M6": "BEAR", "Y1": "BULL"}, "BEAR"),      # no 1M: the 6M, never the 5D
    ({"D5": "BULL", "Y1": "BEAR"}, "BEAR"),
    ({"M1": "BULL", "M6": "BEAR"}, "BULL"),
    ({"D5": "BULL"}, None),
])
def test_app_worker_and_replay_read_the_same_higher_trend(owner, page, monkeypatch, have, expected):
    reports = {Timeframe[tf]: NS(trend=NS(direction=Direction[d])) for tf, d in have.items()}
    used = []
    monkeypatch.setattr(reversal, "reversal_signal", lambda *a: used.append(a[3]) or NS(fired=False))
    for module in (app, worker):
        monkeypatch.setattr(module, "build_day_card", lambda *a, **k: object())
        monkeypatch.setattr(module, "_intraday_frame", lambda reports: None)
    result = a_result(reports=reports)
    app._run_reversal_bots("AAA", result, Print(97.0, SEEN), "regular")
    from_app = len(used)
    worker.run_reversal_bots(owner, "AAA", result, NOW)
    want = Direction[expected] if expected else None
    assert 0 < from_app < len(used) and set(used) == {want}
    assert asof.higher_trend(reports) == want


# --------------------------------------------------------------------------- mark, manage, enter
@pytest.mark.parametrize("who", ["app", "worker"])
@pytest.mark.parametrize("seen, acts", [(SEEN, True), (NOW.timestamp() - 61, False), (None, False)])
def test_a_print_is_marked_then_managed_then_may_enter(owner, page, monkeypatch, who, seen, acts):
    steps = []

    def step(name):
        return lambda *a, **k: steps.append(name) or []
    radar(monkeypatch, a_result(seen=seen), a_plan())
    swingwatch.add("AAA", user_id=owner)
    monkeypatch.setattr(virtualbook, "mark", step("mark"))
    monkeypatch.setattr(virtualbook, "manage", step("manage"))
    for module, names in ((app, ("_run_bots", "_run_reversal_bots", "_run_setup_bots")),
                          (worker, ("run_automatic_bots", "run_reversal_bots", "run_setup_bots"))):
        for name in names:
            monkeypatch.setattr(module, name, step("enter"))
    if who == "app":
        app._radar_body(["AAA"])
    else:
        worker.process_analysis(owner, "AAA", app._run_quiet("AAA"), NOW.to_pydatetime())
    assert steps == (["mark", "manage", "enter", "enter", "enter"] if acts else [])


# --------------------------------------------------------------------------- closing by hand
def _held_and_armed(owner):
    kw = dict(trader="me", entry=100.0, stop=95.0, target=110.0, now=SEEN - 60, user_id=owner)
    held = virtualbook.open_position(ticker="AAA", **kw)
    armed = virtualbook.open_position(ticker="BBB", kind="breakout_wait", trigger=100.0, **kw)
    return held["id"], armed["id"]


def _by_id(owner):
    return {row["id"]: row for row in book(owner)}


def test_only_an_armed_order_can_be_cancelled_and_only_a_price_sells(owner, page):
    held, armed = _held_and_armed(owner)
    assert virtualbook.close_position(held, None, user_id=owner) is None
    assert virtualbook.cancel_order(held, user_id=owner) is None        # it filled meanwhile
    assert _by_id(owner)[held]["status"] == "open"
    gone = virtualbook.cancel_order(armed, user_id=owner)
    assert (gone["status"], gone["close_reason"], gone["exit_price"], gone["pnl_usd"]) == (
        "closed", "cancelled", None, 0.0)
    assert virtualbook.cancel_order(armed, user_id=owner) is None       # once
    assert virtualbook.close_position(held, 101.0, user_id=owner)["exit_price"] == 101.0


@pytest.mark.parametrize("pick, price, status, reason, warned", [
    ("held", None, "open", None, True),
    ("held", 101.0, "closed", "manual", False),
    ("armed", None, "closed", "cancelled", False),
    ("armed", 99.0, "closed", "cancelled", False),
])
def test_the_close_button(owner, page, monkeypatch, pick, price, status, reason, warned):
    ids = dict(zip(("held", "armed"), _held_and_armed(owner)))
    monkeypatch.setattr(app, "_quiet_price", lambda tk: price and Print(price, SEEN))
    page.selectbox.side_effect = lambda label, options, **_: next(
        (o for o in options if ids[pick] in o), options[0])
    page.button.side_effect = lambda label, **_: label == "Close at market"
    app._portfolio_panel()
    rows = _by_id(owner)
    other = ids["armed" if pick == "held" else "held"]
    assert (rows[ids[pick]]["status"], rows[ids[pick]]["close_reason"]) == (status, reason)
    assert rows[other]["status"] == ("pending" if pick == "held" else "open")
    assert page.warning.called == warned and page.rerun.called != warned
