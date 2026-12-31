"""Decision time and executable fills: nothing printed after a decision may reach it, and
every engine books the same trade at the same instant for the same dollars.

All bars are synthetic. No network and no history file."""
from dataclasses import replace
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import costs, radar_worker, replay, replay_scan, setup_bots, virtualbook
from stockanalyzer.analysis import asof
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups import harness, silver_bullet
from tests.test_replay import _fingerprint
from tests.test_replay_book import _bar, _db, _rev, _session
from tests.test_setups import DAY, _hist, _sb, _sb_session

ET = "America/New_York"


# --------------------------------------------------------------------------- #
# One decision time.
# --------------------------------------------------------------------------- #
def test_a_decision_is_taken_when_the_bar_ends():
    start = pd.Timestamp("2026-12-23 09:45", tz=ET)
    assert asof.decision_at(start) == pd.Timestamp("2026-12-23 09:50", tz=ET)
    assert replace(_bar(0), t=start).decision_at == asof.decision_at(start)
    with pytest.raises(ValueError, match="timezone"):
        asof.decision_at("2026-12-23 09:45")


def _day(day, start, n, seed):
    """``n`` noisy bars, so that every indicator, level and pattern has something to read."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(f"{day} 09:30", periods=n, freq="5min", tz=ET)
    close = start * np.exp(np.cumsum(rng.normal(0.0002, 0.003, n)))
    open_ = np.r_[start, close[:-1]]
    wick = start * 0.002
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + wick,
                         "low": np.minimum(open_, close) - wick, "close": close,
                         "volume": rng.integers(1000, 9000, n).astype(float)}, index=idx)


def _halves(i5):
    how = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    return i5.resample("30min").agg(how).dropna()


def _history(day, drop=None):
    """Five earlier sessions and the first eight bars of ``day``, with 30-minute bars that
    are COMPLETE, the way a history download serves them."""
    from stockanalyzer.data.schedule import calendar
    day = pd.Timestamp(day)
    prior = calendar().sessions_in_range(day - pd.Timedelta(days=12), day - pd.Timedelta(days=1))[-5:]
    full = [_day(d.strftime("%Y-%m-%d"), 100 + n, 78, n) for n, d in enumerate(prior)]
    today = _day(day.strftime("%Y-%m-%d"), 107, 8, 42)
    i30 = _halves(pd.concat([*full, today]))
    if drop:
        today = today[today.index.strftime("%H:%M") != drop]
    dates = pd.bdate_range(end=prior[-1], periods=60)
    step = np.linspace(80, 104, 60)
    daily = pd.DataFrame({"open": step, "high": step + 1.5, "low": step - 1.5,
                          "close": step + 0.4, "volume": 5e6}, index=dates)
    return pd.concat([*full, today]), i30, {Timeframe.M6: daily, Timeframe.Y1: daily}, day


def _decisions(i5, i30, daily, day):
    sess = replay.precompute_day(i5, i30, daily, day, 104.4, ticker="TEST")
    return {b.decision_at.strftime("%H:%M"): (_fingerprint(b), b.snapshot, b.bots, b.scored)
            for b in sess.bars}


@pytest.mark.parametrize("day,drop", [
    ("2026-06-18", None),                    # an ordinary day
    ("2026-11-02", None),                    # the first session after the clocks changed
    ("2026-12-24", None),                    # an early close
    ("2026-06-18", "09:40"),                 # a bar that never printed
])
def test_later_prints_cannot_change_an_earlier_decision(day, drop):
    i5, i30, daily, day = _history(day, drop)
    before = _decisions(i5, i30, daily, day)
    today = i5.index.normalize() == day.tz_localize(ET)
    clock = i5.index.strftime("%H:%M")

    # Change the 09:50 and 09:55 bars and everything after, and the finished half-hours.
    noisy5, noisy30 = i5.copy(), i30.copy()
    noisy5.loc[today & (clock >= "09:50"), ["open", "high", "low", "close"]] *= 1.25
    noisy5.loc[today & (clock >= "09:50"), "volume"] *= 50
    late = noisy30.index.normalize() == day.tz_localize(ET)
    noisy30.loc[late, ["high", "close"]] *= 1.25
    noisy30.loc[late, "volume"] *= 50
    after = _decisions(noisy5, noisy30, daily, day)
    known = [t for t in before if t <= "09:50"]
    assert known[0] == "09:35" and known[-1] == "09:50"
    for t in known:
        assert str(after[t]) == str(before[t]), t
    assert str(after["09:55"]) != str(before["09:55"])      # the 09:50 bar is known by then


def test_a_finished_half_hour_is_read_from_its_exact_end():
    i5, i30, daily, day = _history("2026-06-18")
    start = pd.Timestamp("2026-06-18 09:30", tz=ET)
    i30.loc[start, "close"] = 555.0
    just_before = asof.half_hours(i5, i30, start + pd.Timedelta(minutes=25))
    at_the_end = asof.half_hours(i5, i30, start + pd.Timedelta(minutes=30))
    assert just_before["close"].iloc[-1] == i5.loc[start + pd.Timedelta(minutes=20), "close"]
    assert at_the_end["close"].iloc[-1] == 555.0
    assert just_before.index.is_unique and at_the_end.index.is_unique


# --------------------------------------------------------------------------- #
# Bars that hold both prices, and exits the data never reaches.
# --------------------------------------------------------------------------- #
def test_the_optimistic_bound_only_reorders_the_ambiguous_bar():
    def judge(o, h, lo, c, **kw):
        bars = pd.DataFrame([dict(open=o, high=h, low=lo, close=c)])
        return replay.judge_intraday(bars, 100, 99, 102, 2, **kw)
    assert judge(100, 103, 98, 100) == ("stop", -1)
    assert judge(100, 103, 98, 100, target_first=True) == ("target", 2)
    assert judge(100, 101, 98, 100, target_first=True) == ("stop", -1)   # no target in it
    assert judge(95, 103, 94, 100, target_first=True) == ("stop", -5)    # opened below the stop


def test_the_harness_reports_both_bounds_and_books_the_stop():
    s = _sb_session()
    s.iloc[10, :4] = [98.4, 105, 90, 98.5]
    [t] = harness.run_day(_hist(s), 1, _sb())
    assert t["status"] == "stop" and t["net_r"] < 0 < t["best_r"]
    row = harness.summarize(pd.DataFrame([t])).iloc[0]
    assert row["ambiguous"] == 1 and row["avg_net"] < 0 < row["avg_best"]
    [clean] = harness.run_day(_hist(_sb_session()), 1, _sb())
    assert clean["best_r"] == clean["net_r"]


def _to_the_close(bars):
    """``bars``, then quiet ones up to 15:55."""
    return _session([*bars, *(_bar(i) for i in range(len(bars), 75))])


def test_a_scanned_day_reports_both_bounds(tmp_path):
    sess = _to_the_close([_bar(0, gap_fired=True), _bar(1), _bar(2, high=109, low=101)])
    r = replay_scan.summarize(sess, tmp_path / "scan.db")
    assert r.complete and r.ambiguous == 1 and r.unresolved == 0
    assert r.net_r < 0 < r.best_net_r
    assert r.trades[0]["exit"] == 102 and r.trades[0]["best_r"] > 0
    assert replay_scan.DayResult.from_json(r.to_json()) == r


def test_an_outage_leaves_the_order_open_and_counted(tmp_path):
    """The morning trade stays on the record with no exit. It is neither erased nor closed at
    the last price the data happens to hold."""
    r = replay_scan.summarize(_session([_bar(0, gap_fired=True), _bar(1), _bar(2)]),
                              tmp_path / "scan.db")
    assert not r.complete and r.unresolved == 1
    [t] = r.trades
    assert t["in"] == "09:50" and t["exit"] is None and t["r"] is None
    assert r.net_r == 0 and r.wins == r.losses == 0


def test_slots_that_never_printed_are_named_and_never_fill(tmp_path):
    frame = _sb_session()
    held = replace(_session([_bar(i) for i in range(4)]), session_full=frame.drop(frame.index[[5, 6]]))
    assert held.missing_bars == ("09:55", "10:00")
    # The signal bar is followed by a gap: the next print is not the next bar.
    sess = _session([_bar(0, gap_fired=True), _bar(2), _bar(3)])
    r = replay_scan.summarize(sess, tmp_path / "scan.db")
    assert r.signals and not r.trades
    assert "09:50" in r.missing_bars


# --------------------------------------------------------------------------- #
# The same bars through the harness, the replay book and the live worker path.
# --------------------------------------------------------------------------- #
def _after_the_fill(kind):
    """The Silver Bullet day: signal on the 10:10 bar, fill at the 10:15 open."""
    s = _sb_session()
    if kind == "stop":
        s.iloc[10:, :4] = [98.4, 98.5, 90.0, 90.5]
    elif kind == "gap":
        s.iloc[10:, :4] = [90.0, 90.5, 89.5, 90.2]
    elif kind == "close":
        s.iloc[10:, :4] = [98.4, 98.5, 98.3, 98.4]
    return s


def _replayed(frame, tmp_path):
    hist = _hist(frame)
    bars = []
    for i, (t, x) in enumerate(frame.iterrows()):
        base = _bar(i)
        bars.append(replace(base, t=t, epoch=t.timestamp(), open=x.open, high=x.high, low=x.low,
                            close=x.close, bots=replace(base.bots, reversals=(_rev(),))))
    bars = replay._setup_reads(hist["i5"], hist["daily"], pd.Timestamp(DAY), None, frame, bars)
    only = [replace(b, bots=replace(b.bots, setups=tuple(
        d for d in b.bots.setups if d.variant == silver_bullet.VARIANTS[0].name))) for b in bars]
    sess = replace(_session(only), day=pd.Timestamp(DAY), session_full=frame)
    db = _db(tmp_path)
    for i in range(len(only)):
        replay.apply_bar(sess, i, {"setups": True}, db)
        replay.apply_setups(sess, i, {"setups": True}, db)
    replay.force_flat(sess, db)
    [row] = replay.load_book(db)
    return row


def _worked(frame, owner, monkeypatch):
    """The live worker: one quote at each bar's open, then its low, high and close."""
    monkeypatch.setattr(setup_bots, "LIVE_VARIANTS", (silver_bullet.VARIANTS[0].name,))
    monkeypatch.setattr(radar_worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    monkeypatch.setattr(radar_worker.scored_bots, "live_verdict", lambda *a, **k: None)
    hist = _hist(frame)
    for t, x in frame.iterrows():
        for offset, px in ((1, x.open), (60, x.low), (120, x.high), (299, x.close)):
            now = t + pd.Timedelta(seconds=offset)
            # A working stop inside the bar trades at its own price once touched.
            [held] = virtualbook.load(user_id=owner) or [None]
            if held and held["status"] == "open" and offset == 60 and px < held["stop"] < x.open:
                px = held["stop"]
            virtualbook.mark("TEST", px, now=now.timestamp(), user_id=owner)
            seen = hist["i5"][hist["i5"].index <= now]
            result = NS(quote=NS(price=px, observed_ts=now.timestamp(), prev_close=None),
                        reports={Timeframe.D1: NS(df=seen), Timeframe.Y1: NS(df=hist["daily"])})
            radar_worker.run_setup_bots(owner, "TEST", result, now)
    [row] = virtualbook.load(user_id=owner)
    return row


@pytest.mark.parametrize("kind,reason", [
    ("target", "target_hit"), ("stop", "stop_hit"), ("gap", "stop_hit"), ("close", "eod")])
def test_every_engine_books_the_same_events_and_dollars(kind, reason, tmp_path, owner, monkeypatch):
    frame = _after_the_fill(kind)
    [h] = harness.run_day(_hist(frame), 1, _sb())
    book = _replayed(frame, tmp_path)
    live = _worked(frame, owner, monkeypatch)

    fill = pd.Timestamp(f"{DAY} 10:15", tz=ET)
    assert h["t"] == "10:15" and h["signal_t"] == "10:10"
    assert book["opened_ts"] == fill.timestamp()
    assert 0 <= live["opened_ts"] - fill.timestamp() < 60        # the first quote after it
    for row in (book, live):
        assert row["close_reason"] == reason
        assert row["entry"] == h["entry"] == 97.3
        assert (row["init_stop"], row["target"]) == (h["stop"], h["target"])
        assert row["exit_price"] == pytest.approx(h["raw_exit"], abs=1e-4)
    assert live["shares"] == book["shares"]
    assert live["pnl_usd"] == book["pnl_usd"]
    dollars = [costs.booked_pnl(row) for row in (book, live)]
    assert dollars[0].net_usd == pytest.approx(dollars[1].net_usd, abs=1e-9)
    # The harness reports R on the same stake, fee and drag: the same dollars.
    risk = (h["entry"] - h["stop"]) * book["shares"]
    assert h["net_r"] * risk == pytest.approx(dollars[0].net_usd, abs=0.01)
    assert (h["net_r"] > 0) == (book["pnl_usd"] > 0)
    exits = pd.Timestamp(book["closed_ts"], unit="s", tz="UTC").tz_convert(ET)
    assert exits.strftime("%H:%M") == h["exit_t"]
