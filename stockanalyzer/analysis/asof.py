"""Point-in-time ("as of") frame reconstruction — the no-lookahead primitives.

Rebuilding *exactly what the live radar would have seen at bar t* is the whole
basis of any honest backtest or replay. Getting it subtly wrong (an extra bar, a
completed daily bar where live only had a partial one) silently turns a backtest
into hindsight, and the result looks plausible.

So this lives in one module and every consumer imports it: the intraday backtest
CLI (``daytrade_backtest.py``) and the interactive replay simulator
(``stockanalyzer/replay.py``). See ``algolab/LEARNINGS.md`` — one pure as-of
function shared by every consumer, no drift.

Fidelity notes (parity with the live radar):
- The live 1D frame holds the 5-min bars of the last two TRADING days and the 5D frame
  the 30-min bars of the last five, today included. Each as-of slice is cut the same way
  (`asof_intraday`): on a Monday it still holds Friday.
- The radar analyzes every frame it gets, however short: a fund listed three weeks ago has
  15 daily bars and still a daily trend. So does a replay; a frame is only left out when it
  is empty.
- The radar also reads the year-to-date and the weekly 5-year chart. They are rebuilt when
  the history bundle has them (`asof_weekly` for the week still running).
- The swing guards (`overext`/`leg_spent`, "no chase", ADX, Bollinger) read the
  DAILY frame, whose last bar live is *today's partial bar*. We rebuild that partial
  bar from the session so far (`asof_daily`) — this is what makes a +8% gap trip the
  2σ Bollinger veto, so the diagnosis is faithful.
"""
from __future__ import annotations

import pandas as pd

from stockanalyzer.analysis.engine import analyze_timeframe
from stockanalyzer.data.market_session import is_intraday, regular_bars
from stockanalyzer.data.schema import Timeframe

ET = "America/New_York"
# REG_END is the normal close; an early-close day ends at 13:00, so filter a
# session with ``regular_bars`` (calendar-aware), not ``between_time(.., REG_END)``.
REG_START, OR_END, REG_END = "09:30", "09:45", "16:00"

BAR = pd.Timedelta(minutes=5)


def decision_at(bar_start) -> pd.Timestamp:
    """When a completed five-minute bar may first be acted on: its END, timezone-aware.

    A bar is labelled with its start, so its close and volume are unknown until five
    minutes later. Everything that decides on a bar uses this one instant. A quote is
    different: it uses its own receipt time (``setup_bots.current_price``)."""
    start = pd.Timestamp(bar_start)
    if start.tzinfo is None:
        raise ValueError(f"a decision time needs a timezone: {bar_start}")
    return start + BAR


def naive_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """ET wall-clock dates as a tz-naive index (so it compares to the daily frames)."""
    idx = index.tz_localize(None) if index.tz is not None else index
    return idx.normalize()


def trading_days(intraday5: pd.DataFrame) -> list[pd.Timestamp]:
    """Distinct ET dates that actually opened a regular session (have a 09:30 bar)."""
    reg = regular_bars(intraday5)
    return sorted(set(naive_dates(reg.index)))


def asof_intraday(intraday: pd.DataFrame, t: pd.Timestamp, days: int) -> pd.DataFrame:
    """Bars up to and including t from the last `days` trading dates, t's own included:
    what a live download of that many days returns."""
    known = intraday[intraday.index <= t]
    dates = naive_dates(known.index)
    kept = dates.unique().sort_values()[-days:]
    return known[dates >= kept[0]] if len(kept) else known


def day_bars(intraday: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
    """All bars whose ET date == day (day is a tz-naive normalized date)."""
    return intraday[naive_dates(intraday.index) == day]


def session_upto(intraday5: pd.DataFrame, day: pd.Timestamp,
                 t: pd.Timestamp) -> pd.DataFrame:
    """Regular-session bars of `day` from the open through t."""
    d = regular_bars(day_bars(intraday5, day))
    return d[d.index <= t]


def asof_daily(daily_prior: pd.DataFrame, session_bars: pd.DataFrame,
               day: pd.Timestamp) -> pd.DataFrame:
    """Daily frame = completed prior days + today's PARTIAL bar built from the
    session so far. This is what the live daily frame looks like intraday, so the
    Bollinger/overextension/chase guards see the gap (the whole point)."""
    if session_bars.empty:
        return daily_prior
    today = pd.DataFrame({
        "open": [float(session_bars["open"].iloc[0])],
        "high": [float(session_bars["high"].max())],
        "low": [float(session_bars["low"].min())],
        "close": [float(session_bars["close"].iloc[-1])],
        "volume": [float(session_bars["volume"].sum())],
    }, index=[day])
    return pd.concat([daily_prior, today])


def year_before(daily: pd.DataFrame, day) -> pd.DataFrame:
    """The daily bars a one-year download holds before ``day``."""
    day = pd.Timestamp(day).normalize()
    dates = naive_dates(daily.index)
    return daily[(dates >= day - pd.DateOffset(years=1)) & (dates < day)]


def asof_weekly(weekly: pd.DataFrame, daily_prior: pd.DataFrame,
                session_bars: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
    """Weekly frame = the finished weeks + this week so far, labelled with its Monday."""
    monday = day - pd.Timedelta(days=day.weekday())
    done = weekly[naive_dates(weekly.index) < monday]
    week = asof_daily(daily_prior[naive_dates(daily_prior.index) >= monday], session_bars, day)
    return asof_daily(done, week, monday)


def half_hours(i5, i30, decided):
    """Open-stamped frames. Rebuild the incomplete interval from known prints only."""
    width, step = pd.Timedelta(minutes=30), BAR
    start = decided.floor("30min")
    done = i30[i30.index + width <= decided]
    part = i5[(i5.index >= start) & (i5.index + step <= decided)]
    if not len(part) or not part.index.equals(pd.date_range(start, end=decided - step, freq=step)):
        return done
    bar = pd.DataFrame({"open": [part["open"].iloc[0]], "high": [part["high"].max()],
                        "low": [part["low"].min()], "close": [part["close"].iloc[-1]],
                        "volume": [part["volume"].sum()]}, index=[start])
    return pd.concat([done, bar])


def _eastern(df: pd.DataFrame) -> pd.DataFrame:
    idx = df.index
    return df.set_axis(idx.tz_convert(ET) if idx.tz is not None else idx.tz_localize(ET))


def refreshed(frames: dict) -> dict:
    """The live charts with today's part rebuilt from the five-minute one.

    Each chart is downloaded on its own clock and kept for a while: the five-minute one for a
    minute, the six-month one for six hours, the yearly one for twelve. A daily chart from
    before the open has no candle for today; one from 10:00 shows the price of 10:00 until
    16:00. The guards that read it (Bollinger, trend, no-chase, momentum) would judge that
    old price. Here today's half-hours, today's daily candle and this week's weekly one come
    from the newest five-minute bars, the way a replay builds them.

    Before the open, and without a five-minute chart, the frames are returned as they are; so
    is a frame that already knows a later day than the five-minute one."""
    five = frames.get(Timeframe.D1)
    if five is None or not isinstance(five.index, pd.DatetimeIndex) or not is_intraday(five):
        return frames
    five = _eastern(five)
    day = naive_dates(five.index)[-1]
    today = day_bars(five, day)
    sess = regular_bars(today)
    if not len(sess):
        return frames

    def labelled(label, frame):                    # on the frame's own clock
        tz = frame.index.tz
        return label if tz is None else label.tz_localize(tz)

    def before(frame, label):
        return frame[naive_dates(frame.index) < label]

    def usable(frame, label):
        return (frame is not None and isinstance(frame.index, pd.DatetimeIndex) and len(frame)
                and naive_dates(frame.index)[-1] <= label)

    out = dict(frames)
    half = frames.get(Timeframe.D5)
    if half is not None and is_intraday(half) and usable(_eastern(half), day):
        now30 = today.groupby(today.index.floor("30min")).agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        out[Timeframe.D5] = pd.concat([before(_eastern(half), day), now30]).tz_convert(half.index.tz or ET)
    for tf in (Timeframe.M1, Timeframe.M6, Timeframe.YTD, Timeframe.Y1):
        frame = frames.get(tf)
        if usable(frame, day):
            out[tf] = asof_daily(before(frame, day), sess, labelled(day, frame))
    weekly = frames.get(Timeframe.Y5)
    newest = next((out[tf] for tf in (Timeframe.Y1, Timeframe.M6, Timeframe.M1) if tf in out), None)
    monday = day - pd.Timedelta(days=day.weekday())
    if usable(weekly, monday) and usable(newest, day):
        week = newest[naive_dates(newest.index) >= monday]
        out[Timeframe.Y5] = asof_daily(before(weekly, monday), week, labelled(monday, weekly))
    return out


def asof_reports(intraday5, intraday30, daily, day, t) -> dict:
    """The full multi-timeframe view the radar would have had at bar t."""
    sess = session_upto(intraday5, day, t)
    reports: dict = {}
    d1 = asof_intraday(intraday5, t, days=2)
    if len(d1):
        reports[Timeframe.D1] = analyze_timeframe(d1)
    decided = decision_at(t)
    d5 = asof_intraday(half_hours(intraday5, intraday30, decided), t, days=5)
    if len(d5):
        reports[Timeframe.D5] = analyze_timeframe(d5)
    prior: dict = {}
    for tf in (Timeframe.M1, Timeframe.M6, Timeframe.YTD, Timeframe.Y1, Timeframe.Y5):
        base = daily.get(tf)
        if base is None:
            continue
        if tf is Timeframe.Y5:
            if Timeframe.Y1 not in prior:
                continue
            frame = asof_weekly(base, prior[Timeframe.Y1], sess, day)
        else:
            prior[tf] = base[naive_dates(base.index) < day]
            frame = asof_daily(prior[tf], sess, day)
        if len(frame):
            reports[tf] = analyze_timeframe(frame)
    return reports


def decision_rep(reports: dict):
    """Same preference the radar uses (D5 → D1 → M1)."""
    for tf in (Timeframe.D5, Timeframe.D1, Timeframe.M1):
        if reports.get(tf) is not None:
            return reports[tf]
    return None


def higher_trend(reports: dict):
    """The prevailing (daily) trend direction the reversal engine gates on."""
    for tf in (Timeframe.M1, Timeframe.M6, Timeframe.Y1):
        rep = reports.get(tf)
        if rep is not None:
            return rep.trend.direction
    return None
