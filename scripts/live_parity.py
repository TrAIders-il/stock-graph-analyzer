"""Does the replay trade like the running instance? Two ways to ask, one table as the answer.

``load``      adds the bars Yahoo has now to a folder and never replaces what is there
              (``parity_archive.py``). Run it at least every three weeks, or 1-minute bars are lost.
``simulate``  runs the radar worker's OWN code (``process_analysis`` and ``protection_pass``)
              through past sessions on a simulated clock. Every step it gets the frames a
              live download would have held at that second, with the bar still forming. Its
              book is then compared with the replay's book of the same day.
``compare``   takes the trades the running instance really booked (``scripts/fetch_trades.sh``
              writes them to ``exports/<time>/all.json``) and compares those with the replay.

    python scripts/live_parity.py load SNXX SNDQ --hist DIR
    python scripts/live_parity.py simulate SNXX SNDQ --hist DIR --from 2026-12-01 --to 2026-12-23
    python scripts/live_parity.py compare exports/<time>/all.json --hist DIR [--tree CHECKOUT]

Both only read bars and books; nothing is written to a database outside a temporary folder.

``simulate --evidence`` works on a copy of the folder that no later ``load`` touches.
It builds the bar still forming from 1-minute bars, which Yahoo keeps for 30 days.
Inside a minute, and inside a 5-minute bar of an older session, it walks open, low, high,
close in straight lines, the order the replay assumes (``--path assumed`` does so always).
``--step`` is the time between two radar looks at a ticker; the exits are checked every 30
seconds, as in the worker.

``compare`` is only fair with the code that made the trades: point ``--tree`` at a checkout of
the deployed commit. Yahoo keeps 60 days of 5-minute bars, so older trades have no replay.
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
_tree = next((sys.argv[i + 1] for i, a in enumerate(sys.argv[:-1]) if a == "--tree"), None)
sys.path.insert(0, str(Path(_tree or os.environ.get("LIVE_PARITY_TREE") or ROOT).resolve()))

import pandas as pd  # noqa: E402

if __package__:
    from . import algo_evidence as proof, parity_archive as archive
else:
    import algo_evidence as proof
    import parity_archive as archive

ET = "America/New_York"
BAR_S = 300
PROTECT_S = 30                 # seconds between two passes of the exit thread


# --------------------------------------------------------------------------- #
# What a live download holds at one second of a past session.
# --------------------------------------------------------------------------- #
def path_price(bar, second: float, length: float = BAR_S) -> tuple[float, float, float]:
    """(price, high so far, low so far) ``second`` seconds into a bar: O → L → H → C."""
    legs = [bar.open, bar.low, bar.high, bar.close]
    x = min(max(second / length, 0.0), 1.0) * 3
    k = min(int(x), 2)
    price = legs[k] + (legs[k + 1] - legs[k]) * (x - k)
    seen = [bar.open, *legs[1:k + 1], price]
    return price, max(seen), min(seen)


def one_bar(bars: pd.DataFrame, label) -> pd.DataFrame:
    """``bars`` as the one candle a wider chart draws for them."""
    return pd.DataFrame({"open": [bars.open.iloc[0]], "high": [bars.high.max()], "low": [bars.low.min()],
                         "close": [bars.close.iloc[-1]], "volume": [bars.volume.sum()]}, index=[label])


def _so_far(bar, start: pd.Timestamp, now: pd.Timestamp, length: int) -> pd.DataFrame:
    second = (now - start).total_seconds()
    price, high, low = path_price(bar, second, length)
    return pd.DataFrame({"open": [bar.open], "high": [high], "low": [low], "close": [price],
                         "volume": [bar.volume * second / length]}, index=[start])


class Feed:
    """The provider the worker reads, frozen at ``self.now``."""

    name = "past"

    def __init__(self, bundles: dict[str, dict], cache: bool = False):
        self.raw = bundles
        self.now: pd.Timestamp | None = None
        self.cache = cache
        self._memo: dict = {}
        self._kept: dict = {}              # (ticker, frame) -> (downloaded at, frame)

    def at(self, now: pd.Timestamp) -> None:
        self.now, self._memo = now, {}

    def open_day(self, ticker: str) -> None:
        """What the cache holds at the open: the radar wakes at 04:00 and downloads all."""
        from stockanalyzer.data.schema import Timeframe as T
        now = self.now
        self.at(now.normalize() + pd.Timedelta(hours=4))
        for tf in T:
            self.download(ticker, tf)
        self.at(now)

    def _i5(self, ticker: str) -> pd.DataFrame:
        i5 = self.raw[ticker]["i5"]
        start = self.now.floor("5min")
        done = i5[i5.index < start]
        if start not in i5.index:
            return done
        minutes = self.raw[ticker].get("i1")
        if minutes is not None:
            minutes = minutes.loc[start:start + pd.Timedelta(seconds=BAR_S - 1)]
        if minutes is None or not len(minutes):
            return pd.concat([done, _so_far(i5.loc[start], start, self.now, BAR_S)])
        now = self.now.floor("1min")
        parts = [minutes[minutes.index < now]]
        if now in minutes.index:
            parts.append(_so_far(minutes.loc[now], now, self.now, 60))
        seen = pd.concat(parts)
        return pd.concat([done, one_bar(seen, start)]) if len(seen) else done    # no print yet

    @staticmethod
    def _last_days(df: pd.DataFrame, n: int) -> pd.DataFrame:
        dates = df.index.tz_localize(None).normalize()
        keep = sorted(set(dates))[-n:]
        return df[dates >= keep[0]] if keep else df

    def frame(self, ticker: str, tf) -> pd.DataFrame:
        from stockanalyzer.data.market_session import regular_bars
        from stockanalyzer.data.schema import Timeframe as T
        ticker = ticker.upper()
        if ticker not in self.raw:
            raise ValueError(f"no history for {ticker}")
        key = (ticker, tf)
        if key in self._memo:
            return self._memo[key]
        i5 = self._i5(ticker)
        if tf == T.D1:
            out = self._last_days(i5, 2)
        elif tf == T.D5:
            start = self.now.floor("30min")
            i30 = self.raw[ticker]["i30"]
            part = i5[i5.index >= start]
            out = i30[i30.index < start]
            if len(part):
                out = pd.concat([out, one_bar(part, start)])
            out = self._last_days(out, 5)
        else:
            today = self.now.tz_localize(None).normalize()
            daily = self.raw[ticker]["daily"]
            longest = daily.get("2Y", daily[T.Y1])
            monday = today - pd.Timedelta(days=today.weekday())
            since = {T.M1: today - pd.DateOffset(months=1), T.M6: today - pd.DateOffset(months=6),
                     T.YTD: pd.Timestamp(today.year, 1, 1), T.Y5: monday}.get(tf, today - pd.DateOffset(years=1))
            dates = pd.DatetimeIndex(longest.index).tz_localize(None).normalize()
            out = longest[(dates >= since) & (dates < today)]
            sess = regular_bars(i5[i5.index.tz_localize(None).normalize() == today])
            if len(sess):
                out = pd.concat([out, one_bar(sess, today)])
            if tf == T.Y5:
                if T.Y5 not in daily:
                    raise ValueError("no weekly bars in the history bundle")
                weeks = daily[T.Y5]
                done = weeks[weeks.index < monday]
                out = pd.concat([done, one_bar(out, monday)]) if len(out) else done    # Monday, before the open
        self._memo[key] = out
        return out

    def download(self, ticker, tf):
        self._kept[ticker, tf] = (self.now, self.frame(ticker, tf))

    def cached(self, ticker, timeframe, live_mode=False):
        return self.fetch_cached(ticker, timeframe, live_mode)

    def fetch_cached(self, ticker, timeframe, live_mode=False, notices=None):
        """The provider's own rule: the last download while it is younger than its TTL."""
        from stockanalyzer.data.cache import ttl_for
        if not self.cache:
            return self.frame(ticker, timeframe).copy()
        kept = self._kept.get((ticker, timeframe))
        if kept is None or (self.now - kept[0]).total_seconds() > ttl_for(timeframe.value, live_mode):
            self.download(ticker, timeframe)
        return self._kept[ticker, timeframe][1].copy()


def remembered(analyze):
    """``analyze`` without the work on a chart it has just seen. Bars never change once
    printed, so two charts of one ticker with equal ends and an equal last bar are equal."""
    seen: dict = {}

    def run(df, *args, **kwargs):
        key = (len(df), df.index[0], df.index[-1], *df.iloc[-1])
        if key not in seen:
            if len(seen) > 40:
                seen.pop(next(iter(seen)))
            seen[key] = analyze(df, *args, **kwargs)
        return seen[key]
    return run


@contextmanager
def past_clock(feed: Feed):
    """Everything the worker asks for the time or for data gets the past."""
    import time as clock

    from stockanalyzer import pipeline, sectors, session, setup_bots
    from stockanalyzer.data import providers
    with patch.object(clock, "time", lambda: feed.now.timestamp()), \
         patch.object(session, "now_et", lambda: feed.now), \
         patch.object(providers, "get_provider", lambda *a, **k: feed), \
         patch.object(pipeline, "get_provider", lambda *a, **k: feed), \
         patch.object(pipeline, "analyze_timeframe", remembered(pipeline.analyze_timeframe)):
        def tick(now: pd.Timestamp) -> None:
            feed.at(now)
            for memo in (setup_bots._REF_MEMO, sectors._MEMO):
                memo.clear()
            setup_bots._MARKET_MEMO.update(at=0.0, df=None)
        yield tick


def work_day(bundles: dict, ticker: str, day, links, step: int = 60, cache: bool = False) -> list[dict]:
    """The worker's book after one past session of ``ticker``, from an empty one."""
    from stockanalyzer import etf_links, radar_worker, swingwatch, virtualbook
    from stockanalyzer.db import sandbox
    from stockanalyzer.data.market_session import regular_bars
    from stockanalyzer.db.repositories.swingwatch import SwingWatchRepository
    from stockanalyzer.pipeline import analyze_ticker
    feed = Feed(bundles, cache)
    i5 = bundles[ticker]["i5"]
    day = pd.Timestamp(day).normalize()
    sess = regular_bars(i5[i5.index.tz_localize(None).normalize() == day])
    with tempfile.TemporaryDirectory(prefix="live-parity-") as tmp:
        db = Path(tmp) / "book.db"
        try:
            with sandbox.sandbox_book(db) as owner, past_clock(feed) as tick, \
                    patch.object(swingwatch, "assignment_is_active", lambda *a, **k: True), \
                    patch.object(swingwatch, "lock_active_assignment", lambda *a, **k: True):
                tick(sess.index[0])
                if cache:
                    feed.open_day(ticker)
                SwingWatchRepository().add(owner, ticker)
                for link in links:
                    etf_links._LINKS.upsert(owner, link.etf, link.underlying, link.leverage, link.source)
                for t in sess.index:
                    for second in range(1, BAR_S, PROTECT_S):
                        now = t + pd.Timedelta(seconds=second)
                        tick(now)
                        radar_worker.protection_pass(provider=feed, now=now)
                        if (second - 1) % step:
                            continue
                        result = analyze_ticker(ticker, include_fundamentals=False, live_mode=True)
                        radar_worker.process_analysis(owner, ticker, result, now.to_pydatetime())
                return [r for r in virtualbook.load(user_id=owner)
                        if r["close_reason"] != "cancelled" and r["status"] != "pending"]
        finally:
            sandbox.release(db)


def live_bots() -> set[str]:
    """The bots the running instance has. A replay also tries setups nobody trades yet."""
    from stockanalyzer import traders
    return {t.name for t in traders.registry() if t.live}


def replay_day(hist: dict, ticker: str, day) -> list[dict]:
    """The replay's book of the same session, from an empty one: the live bots' trades."""
    from stockanalyzer import replay, replay_scan
    from stockanalyzer.db import sandbox
    day = pd.Timestamp(day).normalize()
    prev = hist["prev_close"].get(day)
    sess = replay.precompute_day(hist["i5"], hist["i30"], hist["daily"], day, prev, ticker=ticker,
                                 market_i5=hist.get("market_i5"),
                                 market_sign=int(hist.get("market_sign", 1)),
                                 sector=hist.get("sector"), ref=hist.get("ref"))
    with tempfile.TemporaryDirectory(prefix="live-parity-") as tmp:
        db = Path(tmp) / "book.db"
        try:
            for i in range(len(sess.bars)):
                replay.apply_bar(sess, i, replay_scan.ALL_BOTS, db)
                replay.apply_setups(sess, i, replay_scan.ALL_BOTS, db)
            if sess.complete:
                replay.force_flat(sess, db)
            return [r for r in replay.load_book(db) if r["trader"] in live_bots()
                    and r["close_reason"] != "cancelled" and r["status"] != "pending"]
        finally:
            sandbox.release(db)


# --------------------------------------------------------------------------- #
# The comparison.
# --------------------------------------------------------------------------- #
def _when(row: dict) -> float:
    ts = row.get("activated_ts") or row["opened_ts"]
    return ts if isinstance(ts, (int, float)) else pd.Timestamp(ts).timestamp()


class Ambiguous(ValueError):
    """A bot has two trades on one ticker-day, so nobody can say which matches which."""


def pair(live: list[dict], replayed: list[dict]) -> list[dict]:
    """One line per trade either side made on one ticker-day. A bot trades a ticker once a
    day, so its name is the key. The same trade means the same signal
    (``algo_evidence.signal_gap``) left for the same reason."""
    from stockanalyzer import costs
    for side, rows in (("live", live), ("replay", replayed)):
        duplicates = [k for k, n in Counter(r["trader"] for r in rows).items() if n > 1]
        if duplicates:
            raise Ambiguous(f"ambiguous {side} matches on one ticker-day: {duplicates}")
    a, b = ({r["trader"]: r for r in rows} for rows in (live, replayed))
    out = []
    for name in sorted({*a, *b}):
        x, y = a.get(name), b.get(name)
        line = {"trader": name, "ticker": (x or y)["ticker"]}
        for side, r in (("live", x), ("replay", y)):
            if r is not None:
                t = pd.Timestamp(_when(r), unit="s", tz="UTC").tz_convert(ET)
                line[side] = {"in": f"{t:%H:%M:%S}", "ts": _when(r), "shares": r.get("shares") or 0.0,
                              "entry": r["entry"], "stop": r.get("init_stop") or r["stop"],
                              "target": r["target"], "exit": r.get("exit_price"),
                              "why": r.get("close_reason") or r["status"],
                              "net": costs.booked_pnl(r).net_usd if r.get("exit_price") else None}
        if x is None or y is None:
            line["verdict"] = "replay only" if x is None else "live only"
        else:
            line["late_s"] = round(_when(x) - _when(y))
            line["entry_diff_pct"] = round((x["entry"] / y["entry"] - 1) * 100, 3)
            line["apart"] = proof.signal_gap(line["live"], line["replay"])
            same_entry = not line["apart"]
            same_exit = line["live"]["why"] == line["replay"]["why"]
            line["verdict"] = ("same" if same_entry and same_exit else
                               "other exit" if same_entry else "other entry")
            # Signal agreement can hide a stop gap, different quantity or different fees.
            left, right = line["live"], line["replay"]
            line["execution"] = "unresolved"
            if all(r[k] is not None for r in (left, right) for k in ("exit", "net")):
                line["exit_diff"] = round(left["exit"] - right["exit"], 6)
                line["net_diff"] = round(left["net"] - right["net"], 2)
                line["execution"] = ("different" if line["exit_diff"] or line["net_diff"]
                                     else "equal exit and net")
        out.append(line)
    return out


def summary(lines: list[dict]) -> dict:
    """Per bot: how many trades both sides made, and what each side earned with them."""
    out: dict[str, dict] = {}
    for x in lines:
        s = out.setdefault(x["trader"], {"verdicts": Counter(), "live_net": 0.0, "replay_net": 0.0})
        s["verdicts"][x["verdict"]] += 1
        for side in ("live", "replay"):
            s[f"{side}_net"] += (x.get(side) or {}).get("net") or 0.0
    return out


def render(lines: list[dict], heading: str, notes: list[str]) -> str:
    total = Counter(x["verdict"] for x in lines)
    both = sum(total[k] for k in ("same", "other exit", "other entry"))
    out = [f"# {heading}", "", *[f"- {n}" for n in notes], "",
           f"{len(lines)} trades on either side: {both} made by both ({total['same']} the same, "
           f"{total['other exit']} with another exit, {total['other entry']} with another entry), "
           f"{total['live only']} only live, {total['replay only']} only in the replay.", "",
           "| Bot | Same | Other exit | Other entry | Live only | Replay only | Live net $ | Replay net $ |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, s in sorted(summary(lines).items()):
        v = s["verdicts"]
        out.append(f"| `{name}` | {v['same']} | {v['other exit']} | {v['other entry']} | {v['live only']} "
                   f"| {v['replay only']} | {s['live_net']:+.2f} | {s['replay_net']:+.2f} |")
    matched = [x for x in lines if x["verdict"] == "same"]
    diffs = [x for x in matched if x.get("execution") == "different"]
    unknown = sum(x.get("execution") in (None, "unresolved") for x in matched)
    out += ["", f"Same means bought in the same five-minute bar, with entry, stop and target within "
            f"{proof.RISK_TOL:g} R of the replay's plan and equal money, and left for the same reason. "
            f"Of {len(matched)} such pairs, {len(diffs)} differ in exit price or net dollars "
            f"and {unknown} have unresolved exits.", "", "## Every difference", ""]
    side = lambda s: ("no trade" if s is None else  # noqa: E731
                      f"{s['in']} at {s['entry']:.4f}, stop {s['stop']:.4f}, target {s['target']:.4f}, {s['why']}"
                      + ("" if s["net"] is None else f" at {s['exit']:.4f}, {s['net']:+.2f} $"))
    diffs = [x for x in lines if x["verdict"] != "same" or x.get("execution") != "equal exit and net"]
    out += [f"- {x['day']} {x['ticker']} `{x['trader']}`, {x['verdict']} "
            f"{x.get('apart') or x.get('execution', '')}: live {side(x.get('live'))}; "
            f"replay {side(x.get('replay'))}" for x in diffs] or ["None."]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
def _load(folder: Path, ticker: str) -> dict:
    out = pickle.loads((folder / f"{ticker}.pkl").read_bytes())
    minutes = folder / f"{ticker}.minutes"
    return {**out, "i1": pickle.loads(minutes.read_bytes())} if minutes.exists() else out


def yf_minutes(ticker: str) -> pd.DataFrame:
    """The 1-minute bars Yahoo still has: 28 days, asked for a week at a time."""
    import yfinance as yf

    from stockanalyzer.data.schema import validate_ohlcv
    end = pd.Timestamp.now(tz=ET).tz_localize(None).normalize() + pd.Timedelta(days=1)
    parts = []
    for back in (28, 21, 14, 7):
        a = end - pd.Timedelta(days=back)
        df = yf.download(ticker, start=f"{a:%Y-%m-%d}", end=f"{a + pd.Timedelta(days=7):%Y-%m-%d}", interval="1m",
                         auto_adjust=False, progress=False, threads=False, prepost=True)
        if df is not None and len(df):
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            parts.append(validate_ohlcv(df.rename(columns=str.lower)))
    if not parts:
        raise ValueError("Yahoo sent no 1-minute bars")
    out = pd.concat(parts)
    out.index = pd.DatetimeIndex(out.index).tz_convert(ET)
    return out[~out.index.duplicated()].sort_index()


def load(a) -> int:
    """Exit code: 0 all merged, 1 something could not be, 3 merged, but a bar has two values."""
    from stockanalyzer import etf_links, replay, sectors
    folder, asof = Path(a.hist), pd.Timestamp.now(tz=ET)
    folder.mkdir(parents=True, exist_ok=True)
    if before := archive.adopt(folder):
        print(f"This folder is older than the archive. As it was: {before}")
    names = {t: {"names": etf_links._NAME_LOOKUP(t)} for t in a.tickers}
    known = folder / "fund-names.json"
    old = json.loads(known.read_text(encoding="utf-8")) if known.exists() else {}
    failed = [f"{t}: Yahoo now calls it {names[t]['names']}, the archive keeps {old[t]['names']}"
              for t in names if t in old and old[t]["names"] != names[t]["names"]]
    if set(names) - set(old):
        known.write_text(json.dumps({**names, **old}, indent=1), encoding="utf-8")
    names |= old
    follows = {etf_links.classify(t, names[t]["names"]).underlying for t in a.tickers} - {etf_links.UNKNOWN}
    wanted, disputed = {"QQQ", *a.tickers, *follows}, 0
    for t in sorted(wanted | {b for t in wanted for b in sectors.BENCHMARKS.get(t, ())}):
        minutes = None
        try:                                    # one failed download must not cost the others their bars
            if t in a.tickers:
                minutes = yf_minutes(t)
        except Exception as exc:
            failed.append(f"{t}, 1-minute bars: {exc}")
        try:
            got = archive.keep(folder, t, replay.load_history(t), minutes, asof)
        except Exception as exc:
            failed.append(f"{t}: {type(exc).__name__}: {exc}")
            continue
        disputed += got["conflicts"]
        print(f"{t}: new bars " + ", ".join(f"{got['added'].get(k, 0)} {name}" for k, name in (
            ("i5", "of 5 minutes"), ("i1", "of 1 minute"))) + f", {got['conflicts']} new conflicts")
    for t in a.tickers:
        if (folder / f"{t}.pkl").exists():
            b = _load(folder, t)
            days = [f"{d:%Y-%m-%d}" for d in b["days"]]
            seen = minute_coverage(b["i5"], b.get("i1"), days)
            print(f"{t}: {len(days)} sessions kept, {seen['complete']} with every minute, {seen['partial']} partial")
    if disputed:
        print(f"{disputed} bars came with other values than before. The first ones stay, both are in "
              f"{folder / proof.CONFLICTS}. No window that ends on or after such a bar can be parity evidence.",
              file=sys.stderr)
    print("\n".join(f"NOT MERGED {x}" for x in failed), end="\n" if failed else "", file=sys.stderr)
    return 1 if failed else 3 if disputed else 0


def _prepare(folder: Path, ticker: str, links):
    """(bundles for the worker, history with references for the replay) of one ticker."""
    from stockanalyzer import etf_links, sectors
    from stockanalyzer.data.schema import Timeframe
    link = next((x for x in links if x.etf == ticker), None) or etf_links.EtfLink(ticker, ticker, 1.0, "plain")
    names = {ticker, "QQQ", link.underlying, *sectors.BENCHMARKS.get(link.underlying, ())}
    bundles = {n: _load(folder, n) for n in names if (folder / f"{n}.pkl").exists()}
    hist = dict(bundles[ticker])
    hist["market_i5"], hist["market_sign"] = bundles["QQQ"]["i5"], link.sign
    if link.follows:
        u = bundles[link.underlying]
        hist["ref"] = {"ticker": link.underlying, "leverage": link.leverage, "i5": u["i5"],
                       "daily": u["daily"][Timeframe.Y1], "sector": u.get("sector") or {}}
    for legs in (hist.get("sector") or {}, (hist.get("ref") or {}).get("sector") or {}):
        for name, (i5, daily) in legs.items():
            bundles.setdefault(name, {"i5": i5, "i30": i5.iloc[:0], "daily": {Timeframe.Y1: daily}})
    return bundles, hist


def _simulate_one(args) -> tuple[str, str, list[dict], str]:
    folder, ticker, day, links, step, path, cache = args
    try:
        bundles, hist = _prepare(Path(folder), ticker, links)
        if path == "assumed":
            bundles = {k: {**b, "i1": None} for k, b in bundles.items()}
        lines = pair(work_day(bundles, ticker, day, links, step, cache), replay_day(hist, ticker, day))
        return ticker, day, [{"day": day, **x} for x in lines], ""
    except Exception as exc:
        import traceback
        return ticker, day, [], f"{type(exc).__name__}: {exc} {traceback.format_exc()[-600:]}"


def complete_days(hist: dict, start: str, end: str) -> list[str]:
    """The sessions whose bars, market and underlying are all there."""
    from stockanalyzer import replay
    from stockanalyzer.data.schedule import inspect_window
    days = [f"{d:%Y-%m-%d}" for d in replay.replayable_days(hist)]
    days = [d for d in days if start <= d <= end]
    if not days:
        return []
    _, problems = inspect_window(hist, days[0], days[-1])
    return [d for d in days if d not in {p["day"] for p in problems}]


def _links(tickers, given: Path | None):
    from stockanalyzer import etf_links
    names = json.loads(given.read_text(encoding="utf-8")) if given and given.exists() else {}
    out = []
    for t in tickers:
        if names.get(t):
            out.append(etf_links.classify(t, names[t]["names"]))
        else:
            link = etf_links.lookup(t)
            if link is None:
                raise SystemExit(f"nobody could say what {t} follows")
            out.append(link)
    return out


def missing_minutes(i5, minutes, day: str) -> tuple[int, list[str]]:
    """(regular-session minutes of ``day``, those without a bar), shortened sessions included. A
    minute nobody traded in looks the same as one that was never delivered: both count as missing."""
    from stockanalyzer.data.market_session import regular_bars
    bars = regular_bars(i5).index.tz_convert(ET)
    seen = set() if minutes is None else set(minutes.index)
    slots = [t + pd.Timedelta(minutes=m) for t in bars[bars.strftime("%Y-%m-%d") == day] for m in range(5)]
    return len(slots), [f"{t:%H:%M}" for t in slots if t not in seen]


def minute_coverage(i5, minutes, days):
    """How many of ``days`` have every minute, some, or none."""
    counts = Counter()
    for day in days:
        due, gone = missing_minutes(i5, minutes, day)
        counts["absent" if len(gone) == due else "partial" if gone else "complete"] += 1
    return counts


def simulate(a) -> int:
    folder = Path(a.hist)
    if a.evidence and (a.start.startswith("0000") or a.end.startswith("9999")):
        raise SystemExit("--evidence needs --from and --to: every session between them has to be there")
    tree = Path(a.tree) if a.tree else ROOT
    if a.evidence:
        folder = archive.freeze(folder)
        print(f"Bars as they are now: {folder}")
    # Before the run: an edit while it works makes the file void.
    bound = {"code": proof.code_id(tree), "data": proof.data_id(folder)} if a.evidence else {}
    covered = {}
    links = _links(a.tickers, folder / "fund-names.json")
    jobs, skipped = [], []
    for t in a.tickers:
        _, hist = _prepare(folder, t, links)
        days = complete_days(hist, a.start, a.end)
        mine = days[-a.max_days:] if a.max_days else days
        jobs += [(str(folder), t, d, links, a.step, a.path, a.cache == "live") for d in mine]
        minutes = hist.get("i1") if a.path == "minutes" else None
        covered |= {(t, d): missing_minutes(hist["i5"], minutes, d) for d in mine}
        coverage = minute_coverage(hist["i5"], minutes, mine)
        skipped.append(f"{t}: {len(mine)} of {len(days)} complete sessions, "
                       f"{coverage['complete']} with every minute, {coverage['partial']} partial, "
                       f"{coverage['absent']} without minutes")
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        done = list(pool.map(_simulate_one, jobs))
    errors = [f"{t} {d}: {e}" for t, d, _, e in done if e]
    lines = [x for *_, rows, _ in done for x in rows]
    dates = sorted(j[2] for j in jobs) or ["none"]
    notes = [
        f"{len(jobs)} ticker-days from {dates[0]} to {dates[-1]}; the radar looked every {a.step} s. {'; '.join(skipped)}.",
        "Links: " + ", ".join(f"{x.etf} follows {x.underlying} {x.leverage:+g}x" for x in links) + "."]
    if errors:
        notes.append(f"**{len(errors)} of these ticker-days failed and are missing below.**")
    report = render(lines, "Worker against replay, on past sessions", notes)
    _write(a, report, {"lines": lines, "errors": errors, "coverage": skipped})
    if a.evidence:
        proof.write_parity(
            a.evidence, **bound, hist=str(folder.resolve()), window=[a.start, a.end],
            tickers={x.etf: x.underlying for x in links},
            settings={"step": a.step, "path": a.path, "cache": a.cache, "max_days": a.max_days},
            sessions=[[t, d, *covered[t, d]] for t, d, _, e in done if not e], lines=lines)
        found = proof.read_parity(a.evidence, tree)
        print("Parity evidence: " + ("; ".join(found["problems"]) or "complete") + ".")
        for name in sorted(live_bots()):
            print(f"- {name}: {proof.unproven(name, found) or 'the replay may be used'}")
            if found["bots"].get(name, {}).get("matched"):
                print(f"  {proof.drift_note(name, found)}")
    if errors:
        print("\n".join(f"ERROR {e}" for e in errors), file=sys.stderr)
    return 1 if errors else 0


def compare(a) -> int:
    folder = Path(a.hist)
    book = json.loads(Path(a.export).read_text(encoding="utf-8"))
    rows = [r for r in book["bot_history"] + book["bot_positions"] if r.get("status") != "pending"
            and r["trader"] != "me" and r.get("horizon_days") == 1]
    by_day: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        day = pd.Timestamp(_when(r), unit="s", tz="UTC").tz_convert(ET).strftime("%Y-%m-%d")
        if a.start <= day <= a.end:
            by_day.setdefault((r["ticker"], day), []).append(r)
    tickers = sorted({t for t, _ in by_day})
    have = [t for t in tickers if (folder / f"{t}.pkl").exists()]
    links = _links(have, folder / "fund-names.json")
    lines, notes = [], []
    for t in have:
        _, hist = _prepare(folder, t, links)
        days = complete_days(hist, a.start, a.end)
        mine = {r["trader"] for (tk, _), rs in by_day.items() if tk == t for r in rs}
        for (tk, day), live in sorted(by_day.items()):
            if tk != t:
                continue
            if day not in days:
                notes.append(f"{t} {day}: {len(live)} live trades have no complete 5-minute bars to replay")
                continue
            replayed = [r for r in replay_day(hist, t, day) if r["horizon_days"] == 1]
            try:
                lines += [{"day": day, **x} for x in pair(live, replayed)]
            except Ambiguous as exc:        # one such day must not hide all the others
                notes.append(f"{t} {day}: {len(live)} live trades not compared, {exc}")
        # sessions on which the replay trades and the instance booked nothing
        for day in days:
            if (t, day) not in by_day:
                lines += [{"day": day, **x} for x in pair([], [
                    r for r in replay_day(hist, t, day) if r["horizon_days"] == 1 and r["trader"] in mine])]
    gone = sorted(set(tickers) - set(have))
    releases = Counter(str(r.get("release") or "unknown") for r in rows)
    notes += [f"No bars for {', '.join(gone)}: those trades were not compared."] if gone else []
    notes.append("Releases that made the trades: " + ", ".join(f"{k} ({n})" for k, n in releases.items())
                 + f". Replayed with the code in {sys.path[0]}.")
    _write(a, render(lines, "Running instance against replay", notes), {"lines": lines})
    return 0


def _write(a, report: str, data: dict) -> None:
    print(report)
    if a.report:
        Path(a.report).write_text(report, encoding="utf-8")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(data, indent=1), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Does the replay trade like the running instance?")
    sub = ap.add_subparsers(dest="mode", required=True)
    for name, run in (("load", load), ("simulate", simulate), ("compare", compare)):
        p = sub.add_parser(name)
        p.set_defaults(run=run)
        if name != "compare":
            p.add_argument("tickers", nargs="+", type=str.upper)
        if name == "simulate":
            p.add_argument("--path", choices=("minutes", "assumed"), default="minutes",
                           help="price path inside a bar: 1-minute bars where there are, or always open-low-high-close")
            p.add_argument("--step", type=int, default=60, choices=(30, 60, 150, BAR_S),
                           help=f"seconds between radar looks; {BAR_S}: only right after each finished bar")
            p.add_argument("--max-days", type=int, help="only the latest N sessions of each ticker")
            p.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 3))
            p.add_argument("--cache", choices=("live", "none"), default="live",
                           help="reuse a download as long as the app does, or download at every look")
            p.add_argument("--evidence", help="also write the file algo_gate.py --parity reads (needs --from, --to)")
        elif name == "compare":
            p.add_argument("export", help="all.json of scripts/fetch_trades.sh")
        p.add_argument("--hist", required=True, help="folder the ``load`` step filled")
        p.add_argument("--tree", help="checkout whose code is used (default: this one)")
        p.add_argument("--from", dest="start", default="0000-00-00")
        p.add_argument("--to", dest="end", default="9999-99-99")
        p.add_argument("--report")
        p.add_argument("--json", dest="json_out")
    a = ap.parse_args(argv)
    if a.tree:
        os.environ["LIVE_PARITY_TREE"] = a.tree        # the worker processes import from it too
    return a.run(a)


if __name__ == "__main__":
    raise SystemExit(main())
