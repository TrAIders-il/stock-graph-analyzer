"""The script that asks whether the replay trades like the running instance."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from scripts import live_parity as lp
from stockanalyzer import replay
from stockanalyzer.analysis import asof
from stockanalyzer.data.schema import OHLCV_COLUMNS, Timeframe as T

ET = "America/New_York"
DAYS = pd.bdate_range("2026-10-12", "2026-10-21")          # a Monday, then into the next week


def _bundle():
    idx = pd.DatetimeIndex([t for d in DAYS for t in pd.date_range(f"{d.date()} 09:30", periods=78, freq="5min")]).tz_localize(ET)
    px = 100 + np.sin(np.arange(len(idx)) / 9) * 3 + np.arange(len(idx)) * 0.01
    i5 = pd.DataFrame({"open": px, "high": px + 0.4, "low": px - 0.5, "close": px + 0.1,
                       "volume": 1000.0 + np.arange(len(idx)) % 7}, index=idx)
    agg = dict(open="first", high="max", low="min", close="last", volume="sum")
    i30 = i5.groupby(i5.index.floor("30min")).agg(agg)
    past = pd.bdate_range("2025-06-02", DAYS[0] - pd.Timedelta(days=1))
    old = pd.DataFrame({"open": 90.0, "high": 95.0, "low": 85.0, "close": 92.0, "volume": 5e5}, index=past)
    days = i5.groupby(i5.index.tz_localize(None).normalize()).agg(agg)
    two = pd.concat([old, days])
    weekly = two.groupby(two.index - pd.to_timedelta(two.index.weekday, unit="D")).agg(agg)
    daily = {T.Y1: two[two.index >= "2025-10-21"], T.M6: two[two.index >= "2026-04-21"], T.Y5: weekly, "2Y": two}
    return {"i5": i5, "i30": i30, "daily": daily}


@pytest.mark.parametrize("day, clock", [("2026-10-19", "10:40"),        # a Monday: the week before is in
                                        ("2026-10-21", "15:55"), ("2026-10-20", "11:55")])
def test_a_finished_bar_gives_the_worker_and_the_replay_the_same_charts(monkeypatch, day, clock):
    """All seven charts, bar for bar. The worker's side is what a download holds at that second."""
    b, t = _bundle(), pd.Timestamp(f"{day} {clock}", tz=ET)
    monkeypatch.setattr(asof, "analyze_timeframe", lambda df: df)
    seen = asof.asof_reports(b["i5"], b["i30"], replay.daily_for_day(b["daily"], day), pd.Timestamp(day), t)
    b["i5"] = b["i5"][b["i5"].index <= t]                     # nothing has printed since
    feed = lp.Feed({"ABC": b})
    feed.at(asof.decision_at(t))
    assert set(seen) == set(T) and list(seen) == list(T)      # in the order the pipeline gives them
    for tf in T:
        pd.testing.assert_frame_equal(feed.frame("ABC", tf), seen[tf], check_freq=False, obj=tf.value)


@pytest.mark.parametrize("utc", [False, True])                      # the database hands out UTC
@pytest.mark.parametrize("day, clock", [("2026-10-19", "15:40"), ("2026-10-21", "14:05")])
def test_a_live_look_reads_the_same_charts_as_the_replay(monkeypatch, day, clock, utc):
    """The app keeps its six-month chart for six hours and the weekly one for a day. Without a
    refresh the guards judge the price of 10:00 all afternoon, and a replay does not."""
    from stockanalyzer import pipeline
    b, t = _bundle(), pd.Timestamp(f"{day} {clock}", tz=ET)
    for frame in (b["i5"], b["i30"]):                     # today it falls a third after the morning
        frame.loc[t.normalize() + pd.Timedelta(hours=11):t.normalize() + pd.Timedelta(hours=20),
                  ["open", "high", "low", "close"]] *= 0.67
    with monkeypatch.context() as m:
        m.setattr(asof, "analyze_timeframe", lambda df: df)
        replayed = asof.asof_reports(b["i5"], b["i30"], replay.daily_for_day(b["daily"], day), pd.Timestamp(day), t)
    b["i5"] = b["i5"][b["i5"].index <= t]

    class Stored(lp.Feed):
        def frame(self, ticker, tf):
            df = super().frame(ticker, tf)
            return (df.tz_convert("UTC") if df.index.tz else df.tz_localize("UTC")) if utc else df
    feed = Stored({"ABC": b}, cache=True)
    feed.at(t.normalize() + pd.Timedelta(hours=9, minutes=31))
    feed.open_day("ABC")
    for hour in (10.01, 13.0):                                 # looks through the day
        feed.at(t.normalize() + pd.Timedelta(hours=hour))
        [feed.fetch_cached("ABC", tf, True) for tf in T]
    feed.at(asof.decision_at(t))
    stale = feed.fetch_cached("ABC", T.M6, True)
    assert stale["close"].iloc[-1] > 1.4 * replayed[T.M6]["close"].iloc[-1]       # the fault
    monkeypatch.setattr(pipeline, "get_provider", lambda prefer=None: feed)
    live = pipeline.analyze_ticker("ABC", include_fundamentals=False, live_mode=True)
    assert not live.errors
    for tf in T:
        got = live.reports[tf].df[OHLCV_COLUMNS]
        assert list(asof.naive_dates(got.index.tz_convert(ET) if tf in (T.D1, T.D5) else got.index)) \
            == list(asof.naive_dates(replayed[tf].index)), tf
        np.testing.assert_allclose(got.to_numpy(float), replayed[tf].to_numpy(float), err_msg=tf.value)


def _app_function(name, **names):
    tree = ast.parse(Path("app.py").read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    scope = dict(names)
    exec(compile(ast.Module([node], []), "app.py", "exec"), scope)
    return scope[name]


def test_the_bots_in_the_app_get_the_same_refreshed_charts():
    """The radar panel and an opened ticker trade bots too. Both must ask for every chart, live,
    and an opened ticker must not start on the page's own charts, which can be 20 minutes old."""
    asked = []

    def analyze(ticker, timeframes=None, **kw):
        asked.append((timeframes, kw["live_mode"]))
        return NS(reports={tf: NS(name=f"new {tf.value}", meta={}) for tf in T if tf != T.Y5})   # one failed
    _app_function("_run_quiet", analyze_ticker=analyze)("ABC")

    state = type("State", (dict,), {"__getattr__": dict.get, "__setattr__": dict.__setitem__})()
    clock = NS(now=1_000_000.0)
    built = lambda *a, **k: NS(swing=None)                                                      # noqa: E731
    refresh = _app_function(
        "_refresh_live_shared", analyze_ticker=analyze, st=NS(session_state=state), Timeframe=T,
        time=NS(time=lambda: clock.now), _ENGINE_REFRESH_S=45, build_verdict=built, build_recommendation=built,
        _reco_context=built, _key_level=built, Strategy=NS(SWING=1, INVESTOR=2))
    ctx = dict(ticker="ABC", prefer="auto", sent=None, pace=None, usecase=None, strategy=1,
               result=NS(reports={tf: NS(name="page", meta={}) for tf in T}))
    first = refresh(ctx)["reports"]
    assert first[T.M6].name == "new 6M" and first[T.Y5].name == "page"
    clock.now += 44
    refresh(ctx)
    assert asked == [(None, True)] * 2                       # the panel's, and one for the page
    clock.now += 2
    refresh(ctx)
    assert len(asked) == 3


def test_a_chart_that_knows_a_later_day_is_left_alone():
    """The five-minute download failed and an old one was served: it must not erase today."""
    b = _bundle()
    feed = lp.Feed({"ABC": b})
    feed.at(pd.Timestamp("2026-10-21 11:00", tz=ET))
    today = {tf: feed.frame("ABC", tf) for tf in T}
    feed.at(pd.Timestamp("2026-10-19 15:55", tz=ET))
    mixed = {**today, T.D1: feed.frame("ABC", T.D1)}
    out = asof.refreshed(mixed)
    assert all(out[tf] is mixed[tf] for tf in T if tf != T.Y5)
    pd.testing.assert_frame_equal(out[T.Y5], mixed[T.Y5], check_freq=False)
    premarket = {**today, T.D1: today[T.D1][:0]}
    assert asof.refreshed(premarket) is premarket and asof.refreshed({}) == {}


def test_the_forming_bar_walks_open_low_high_close():
    bar = pd.Series(dict(open=10.0, high=12.0, low=9.0, close=11.0))
    assert lp.path_price(bar, 0) == (10.0, 10.0, 10.0)
    assert lp.path_price(bar, 100) == (9.0, 10.0, 9.0)
    assert lp.path_price(bar, 200) == (12.0, 12.0, 9.0)
    assert lp.path_price(bar, 300) == (11.0, 12.0, 9.0)
    b = _bundle()
    feed = lp.Feed({"ABC": b})
    feed.at(pd.Timestamp("2026-10-20 10:02", tz=ET))
    last, full = feed.frame("ABC", T.D1).iloc[-1], b["i5"].loc[pd.Timestamp("2026-10-20 10:00", tz=ET)]
    assert last.volume == pytest.approx(full.volume * 0.4) and last.close != full.close
    assert last.high <= full.high and last.low >= full.low


def test_one_minute_bars_replace_the_assumed_path():
    """The bar really went up first: at 10:02:30 the high is known and the low is not."""
    b, start = _bundle(), pd.Timestamp("2026-10-20 10:00", tz=ET)
    full = b["i5"].loc[start]
    b["i1"] = pd.DataFrame([dict(open=full.open, high=full.high, low=full.open, close=full.high, volume=400.0),
                            dict(open=full.high, high=full.high, low=full.open, close=full.open, volume=100.0),
                            dict(open=full.open, high=full.open, low=full.low, close=full.close, volume=500.0)],
                           index=start + pd.to_timedelta([0, 1, 3], unit="min"))
    feed = lp.Feed({"ABC": b})
    feed.at(start + pd.Timedelta(seconds=150))
    bar = feed.frame("ABC", T.D1).loc[start]
    assert (bar.open, bar.high, bar.low, bar.volume) == (full.open, full.high, full.open, 500.0)
    # An illiquid fund: before its first print of the bar there is no bar at all.
    b["i1"] = b["i1"].iloc[1:]
    feed.at(start + pd.Timedelta(seconds=30))
    assert feed.frame("ABC", T.D1).index[-1] == start - pd.Timedelta(minutes=5)


def _row(trader="sb-mkt", at="10:05:01", entry=100.0, stop=98.0, target=104.0, why="target_hit", exit_price=104.0):
    ts = pd.Timestamp(f"2026-10-20 {at}", tz=ET).timestamp()
    return dict(trader=trader, ticker="ABC", opened_ts=ts, activated_ts=ts, entry=entry, stop=stop, init_stop=stop,
                target=target, shares=10.0, fee_usd=5.0, pnl_usd=0.0, status="closed", close_reason=why,
                exit_price=exit_price, snapshot={"drag_per_share": 0.1})


def test_pairs_say_what_differs():
    replayed = [_row(at="10:05:00"), _row("a", "10:05:00"), _row("b", "10:05:00"), _row("c", "10:05:00")]
    live = [_row(entry=100.1), _row("a", why="stop_hit", exit_price=98.0), _row("b", "10:20:00"), _row("d")]
    lines = {x["trader"]: x for x in lp.pair(live, replayed)}
    assert {k: x["verdict"] for k, x in lines.items()} == {
        "sb-mkt": "same", "a": "other exit", "b": "other entry", "c": "replay only", "d": "live only"}
    assert lines["a"]["live"]["net"] == pytest.approx(-26.0) and lines["a"]["replay"]["net"] == pytest.approx(34.0)
    text = lp.render([{"day": "2026-10-20", **x} for x in lines.values()], "Title", ["note"])
    assert "5 trades on either side: 3 made by both (1 the same, 1 with another exit, 1 with another entry), " \
           "1 only live, 1 only in the replay." in text


@pytest.mark.parametrize("live, apart", [
    (_row(at="10:10:01"), "+1 bars apart"), (_row(at="10:09:59"), ""), (_row(entry=100.24), "entry +0.12 R apart")])
def test_the_next_bar_or_a_different_risk_is_another_trade(live, apart):
    """301 seconds and 0.24% used to pass as the same trade."""
    [line] = lp.pair([live], [_row(at="10:05:00")])
    assert (line["verdict"], line["apart"]) == ("other entry" if apart else "same", apart)


def test_minute_coverage_checks_gaps_and_does_not_extrapolate():
    bars = _bundle()["i5"]
    days = ["2026-10-19", "2026-10-20", "2026-10-21"]
    minutes = pd.DataFrame(index=pd.date_range("2026-10-19 09:30", periods=391, freq="min", tz=ET))
    minutes.loc[:, "close"] = 100.
    minutes.loc[pd.Timestamp("2026-10-20 10:00", tz=ET)] = 100.
    assert lp.minute_coverage(bars, minutes, days) == {"complete": 1, "partial": 1, "absent": 1}
    assert lp.minute_coverage(bars, None, days) == {"absent": 3}
    assert lp.missing_minutes(bars, minutes, days[0]) == (390, [])
    due, gone = lp.missing_minutes(bars, minutes, days[1])          # what the parity file records
    assert (due, len(gone), "10:00" in gone, gone[0], gone[-1]) == (390, 389, False, "09:30", "15:59")
    assert lp.minute_coverage(bars, minutes.drop(minutes.index[37]), days[:1]) == {"partial": 1}
    assert lp.missing_minutes(bars, minutes.drop(minutes.index[37]), days[0]) == (390, ["10:07"])


def test_same_signal_can_hide_a_stop_gap_and_duplicate_keys_never_overwrite():
    a = _row(why="stop_hit", exit_price=92)
    b = _row(why="stop_hit", exit_price=98)
    [line] = lp.pair([a], [b])
    assert line["verdict"] == "same" and line["execution"] == "different"
    assert (line["exit_diff"], line["net_diff"]) == (-6, -60)
    report = lp.render([{"day": "2026-10-20", **line}], "Report", [])
    assert "1 differ in exit" in report and "92.0000" in report
    for left, right in (([a, b], [a]), ([a], [a, b])):
        with pytest.raises(ValueError, match="ambiguous"):
            lp.pair(left, right)


def test_an_ambiguous_day_is_reported_and_the_others_are_still_compared(tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace
    twice, once = ({**_row(), "ticker": "TST", "horizon_days": 1} for _ in range(2))
    once["opened_ts"] = once["activated_ts"] = twice["opened_ts"] + 86400
    (tmp_path / "TST.pkl").write_bytes(b"")
    export = tmp_path / "all.json"
    export.write_text(json.dumps({"bot_history": [twice, twice, once], "bot_positions": []}))
    monkeypatch.setattr(lp, "_links", lambda *a: [])
    monkeypatch.setattr(lp, "_prepare", lambda *a: ({}, {}))
    monkeypatch.setattr(lp, "complete_days", lambda *a: ["2026-10-20", "2026-10-21"])
    monkeypatch.setattr(lp, "replay_day", lambda hist, t, day: [once] if day == "2026-10-21" else [twice])
    lp.compare(SimpleNamespace(hist=tmp_path, export=export, start="0", end="9", report=None, json_out=None))
    text = capsys.readouterr().out
    assert "TST 2026-10-20: 2 live trades not compared, ambiguous live" in text and "(1 the same" in text


def test_only_bots_that_trade_are_compared():
    from stockanalyzer import setup_bots
    assert set(setup_bots.LIVE_VARIANTS) <= lp.live_bots()
    assert not {"gfr-2r", "bot-gap-fixed", "bot-BRK"} & lp.live_bots()


def test_a_real_book_is_compared_day_by_day(tmp_path, monkeypatch, capsys):
    """``compare``: exported day trades against the replay; what has no bars is named."""
    import pickle
    (tmp_path / "ABC.pkl").write_bytes(pickle.dumps(_bundle()))
    live = {**_row(), "horizon_days": 1, "release": "abc123"}
    book = {"bot_history": [live, {**live, "ticker": "GONE"}, {**live, "trader": "me"}, {**live, "horizon_days": 3}],
            "bot_positions": [{**live, "status": "pending"}]}
    (tmp_path / "all.json").write_text(json.dumps(book))
    (tmp_path / "fund-names.json").write_text(json.dumps({"ABC": {"kind": "EQUITY", "names": []}}))
    monkeypatch.setattr(lp, "_prepare", lambda *a: ({}, {}))
    monkeypatch.setattr(lp, "complete_days", lambda *a: ["2026-10-20", "2026-10-21"])
    monkeypatch.setattr(lp, "replay_day", lambda hist, t, day: [
        {**_row(at="10:05:00"), "horizon_days": 1}] if day == "2026-10-20" else [])
    out = tmp_path / "out.json"
    assert lp.main(["compare", str(tmp_path / "all.json"), "--hist", str(tmp_path), "--json", str(out)]) == 0
    [line] = json.loads(out.read_text())["lines"]
    assert line["verdict"] == "same" and line["day"] == "2026-10-20"
    text = capsys.readouterr().out
    assert "No bars for GONE" in text and "abc123 (2)" in text
