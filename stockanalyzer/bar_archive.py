"""Long 5-minute history for research: backfill once, then add each finished session.

yfinance serves 5-minute bars for the trailing 60 days only. This keeps Twelve Data's
regular-session bars (from 2020 for most US stocks) in ``archived_bars``. It is
research data: the app, the radar worker and the bots never read it.

What it guarantees:
- **Nothing is requested twice.** ``bar_archive_state.covered_through`` is the last
  stored session; a ticker that already has the last finished session costs 0 requests,
  and a stopped backfill continues where it stopped.
- **Only finished sessions** are stored, never today's forming bars.
- **Splits.** The provider adjusts old prices when a stock splits. Each update re-reads
  the last stored session in the same request; if its prices moved by a common factor,
  the ticker's whole history is fetched again and swapped in one transaction.

The key is ``TWELVEDATA_HISTORY_KEY``, deliberately not ``TWELVEDATA_KEY``: that one
switches the live app and the bots to Twelve Data (``data.providers.get_provider``).
"""
from __future__ import annotations

import functools
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd
from pandas.tseries.holiday import (AbstractHolidayCalendar, GoodFriday, Holiday,
                                    USLaborDay, USMartinLutherKingJr, USMemorialDay,
                                    USPresidentsDay, USThanksgivingDay, nearest_workday,
                                    sunday_to_monday)

from stockanalyzer.data.market_session import regular_bars, regular_end, regular_slots
from stockanalyzer.db.repositories.bar_archive import BarArchiveRepository, normalize

ET = "America/New_York"
BASE_URL = "https://api.twelvedata.com"
MAX_BARS = 5000             # the provider's cap per request
WINDOW_DAYS = 88            # calendar days per request: at most 63 sessions x 78 bars
SETTLE = timedelta(minutes=30)      # wait after the close before a session counts as final
SPLIT_TOLERANCE = 0.02      # a smaller move of old prices is a correction, not a split


class ArchiveError(RuntimeError):
    """The provider refused or returned something unusable."""


class OutOfCredits(ArchiveError):
    """This run's or today's request allowance is used up; continue another day."""


class _NyseHolidays(AbstractHolidayCalendar):
    rules = [
        Holiday("New Year", month=1, day=1, observance=sunday_to_monday),
        USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, start_date="2022-01-01",
                observance=nearest_workday),
        Holiday("Independence Day", month=7, day=4, observance=nearest_workday),
        USLaborDay, USThanksgivingDay,
        Holiday("Christmas", month=12, day=25, observance=nearest_workday),
    ]


@functools.lru_cache(maxsize=1)
def _holidays() -> frozenset:
    return frozenset(d.date() for d in _NyseHolidays().holidays("2015-01-01", "2040-12-31"))


def is_trading_day(day: date) -> bool:
    """Scheduled NYSE session. Unscheduled closures (a day of mourning) are not known."""
    return day.weekday() < 5 and day not in _holidays()


def last_finished_session(now=None) -> date:
    """The latest session whose bars are final at ``now``."""
    ts = pd.Timestamp.now(tz=ET) if now is None else pd.Timestamp(now).tz_convert(ET)
    day = ts.date()
    close = datetime.combine(day, regular_end(day)) + SETTLE
    if not is_trading_day(day) or ts.tz_localize(None) < close:
        day -= timedelta(days=1)
        while not is_trading_day(day):
            day -= timedelta(days=1)
    return day


class TwelveDataHistory:
    """The two calls the archive needs, paced to the free plan and counted."""

    def __init__(self, api_key: str, *, budget: int, per_minute: int = 8, http=None,
                 sleep=time.sleep) -> None:
        if not api_key:
            raise ArchiveError("TWELVEDATA_HISTORY_KEY is not set")
        if http is None:
            import requests
            http = requests.Session()
        self._http, self._sleep = http, sleep
        self._headers = {"Authorization": f"apikey {api_key}"}      # never in the URL
        self._pause = 60.0 / per_minute + 0.2
        self.budget, self.used = budget, 0

    @property
    def left(self) -> int:
        return self.budget - self.used

    def _get(self, path: str, **params) -> dict:
        for attempt in range(4):
            if self.left <= 0:
                raise OutOfCredits(f"request budget of {self.budget} used")
            if self.used:
                self._sleep(self._pause)
            self.used += 1
            try:
                resp = self._http.get(f"{BASE_URL}/{path}", params=params,
                                      headers=self._headers, timeout=30)
                data = resp.json()
            except (OSError, ValueError) as exc:        # network trouble, or not JSON
                if attempt == 3:
                    raise ArchiveError(f"{path}: {type(exc).__name__}") from None
                self._sleep(15)
                continue
            if data.get("status") != "error":
                return data
            code, message = data.get("code"), str(data.get("message", ""))
            if code == 429 and "day" in message.lower():
                raise OutOfCredits("daily allowance used")
            if code == 429 or (code or 0) >= 500:
                self._sleep(61)
                continue
            if code == 400 and "no data" in message.lower():
                return {"values": []}
            raise ArchiveError(f"{path}: {code} {message[:200]}")
        raise ArchiveError(f"{path}: still refused after 4 attempts")

    def earliest(self, ticker: str) -> date:
        data = self._get("earliest_timestamp", symbol=ticker, interval="5min", timezone=ET)
        if not data.get("datetime"):
            raise ArchiveError(f"{ticker}: no 5-minute history")
        return pd.Timestamp(data["datetime"]).date()

    def bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        """Regular-session bars of ``start``..``end`` inclusive, on a UTC index."""
        data = self._get("time_series", symbol=ticker, interval="5min", timezone="UTC",
                         order="ASC", outputsize=MAX_BARS, adjust="splits",
                         start_date=f"{start} 00:00:00", end_date=f"{end} 23:59:00")
        values = data.get("values") or []
        if len(values) >= MAX_BARS:
            raise ArchiveError(f"{ticker}: {start}..{end} hit the {MAX_BARS}-bar cap")
        df = pd.DataFrame(values, columns=["datetime", "open", "high", "low", "close", "volume"])
        df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("datetime"), utc=True))
        df = df.apply(pd.to_numeric, errors="coerce")
        df["volume"] = df["volume"].fillna(0.0)
        df = df.dropna()
        df = df[~df.index.duplicated(keep="last")].sort_index()
        return regular_bars(df)


@dataclass(frozen=True)
class Result:
    ticker: str
    status: str             # saved | up_to_date | partial | failed
    requests: int = 0
    bars: int = 0
    covered_through: date | None = None
    note: str = ""


def _last_day(bars: pd.DataFrame) -> date:
    return bars.index[-1].tz_convert(ET).date()


def _rescaled(repo: BarArchiveRepository, ticker: str, fresh: pd.DataFrame, day: date) -> bool:
    """Did the stored closes of ``day`` move by a common factor (a stock split)?"""
    start = pd.Timestamp(day, tz=ET)
    old = repo.load(ticker, start, start + pd.Timedelta(days=1))["close"]
    both = pd.concat([old, fresh["close"]], axis=1, join="inner")
    if both.empty:
        return False
    return abs(float((both.iloc[:, 1] / both.iloc[:, 0]).median()) - 1) > SPLIT_TOLERANCE


def _refetch(client, repo, ticker: str, first: date, target: date) -> int:
    """Fetch the whole history again, then swap it in at once (all or nothing)."""
    need = (target - first).days // WINDOW_DAYS + 1
    if client.left < need:
        raise OutOfCredits(f"split found: a full refetch needs {need} requests")
    frames, start = [], first
    while start <= target:
        end = min(start + timedelta(days=WINDOW_DAYS - 1), target)
        frames.append(client.bars(ticker, start, end))
        start = end + timedelta(days=1)
    bars = pd.concat([f for f in frames if len(f)])
    repo.save(ticker, bars, first_available=first, covered_through=_last_day(bars), replace=True)
    return len(bars)


def update(ticker: str, client: TwelveDataHistory, repo: BarArchiveRepository,
           target: date | None = None, state: dict | None = None) -> Result:
    """Bring one ticker up to ``target`` (default: the last finished session)."""
    ticker, target = normalize(ticker), target or last_finished_session()
    state = repo.states().get(ticker) if state is None else state
    covered = state["covered_through"] if state else None
    if covered is not None and covered >= target:
        return Result(ticker, "up_to_date", covered_through=covered)
    used, stored = client.used, 0
    try:
        first = state["first_available"] if state else client.earliest(ticker)
        # The last stored session is read again: it is the split check.
        start, check = (covered, True) if covered else (first, False)
        while start <= target:
            end = min(start + timedelta(days=WINDOW_DAYS - 1), target)
            bars = client.bars(ticker, start, end)
            if check and _rescaled(repo, ticker, bars, covered):
                stored = _refetch(client, repo, ticker, first, target)
                return Result(ticker, "saved", client.used - used, stored,
                              repo.states()[ticker]["covered_through"],
                              "split: whole history replaced")
            check = False
            if len(bars):
                covered = _last_day(bars)
                repo.save(ticker, bars, first_available=first, covered_through=covered)
                stored += len(bars)
            start = end + timedelta(days=1)
    except OutOfCredits as exc:
        return Result(ticker, "partial", client.used - used, stored, covered, str(exc))
    except ArchiveError as exc:
        return Result(ticker, "failed", client.used - used, stored, covered, str(exc))
    if covered is None or covered < target:
        return Result(ticker, "partial", client.used - used, stored, covered,
                      f"provider has nothing yet for {target}")
    return Result(ticker, "saved", client.used - used, stored, covered)


WARM_UP = 3        # prints of a session before a volume can be judged at all


def volume_flags(bars: pd.DataFrame) -> pd.Series:
    """What ``repaired_volume`` did with each print: ``"warm-up"`` (one of the session's
    first prints, too early to judge, left as it is), ``"suspicious"`` (replaced by the
    recent median) or ``""``. The raw volumes stay in the archive (``load(raw=True)``), so a
    volume study can drop the flagged prints or run on both."""
    flags = pd.Series("", index=bars.index, dtype=object)
    if bars.empty:
        return flags
    early = bars.groupby(bars.index.tz_convert(ET).date).cumcount() < WARM_UP
    flags[repaired_volume(bars) != bars["volume"].astype(float)] = "suspicious"
    flags[early] = "warm-up"
    return flags


def repaired_volume(bars: pd.DataFrame) -> pd.Series:
    """Causal glitch repair using up to twelve preceding prints within the session.
    See ``volume_flags`` for which prints it could not judge and which it replaced."""
    fixed = bars["volume"].astype(float).copy()
    if bars.empty:
        return fixed
    for _, vol in fixed.groupby(bars.index.tz_convert(ET).date):
        around = vol.shift(1).rolling(12, min_periods=WARM_UP).median().to_numpy()
        so_far = 0.0
        for i, (x, typical) in enumerate(zip(vol.to_numpy(), around)):
            if i >= WARM_UP and x > 5 * typical and x >= 0.5 * so_far:
                x = typical                     # keeps the running total honest
                fixed[vol.index[i]] = x
            so_far += x
    return fixed


def load(ticker: str, start: date | None = None, end: date | None = None,
         repo: BarArchiveRepository | None = None, raw: bool = False) -> pd.DataFrame:
    """Archived bars of ``start``..``end`` inclusive on an Eastern index, the frame
    shape ``replay.yf_intraday`` returns (regular session only). Glitched
    volumes are repaired (``repaired_volume``) unless ``raw``."""
    day = pd.Timedelta(days=1)
    df = (repo or BarArchiveRepository()).load(
        ticker, pd.Timestamp(start, tz=ET) if start else None,
        pd.Timestamp(end, tz=ET) + day if end else None)
    df = df.tz_convert(ET)
    if not raw:
        df["volume"] = repaired_volume(df)
    return df


def coverage(bars: pd.DataFrame, first: date, last: date) -> dict:
    """Stored sessions against the exchange calendar: which are missing or thin."""
    days = pd.Series(bars.index.tz_convert(ET).date).value_counts() if len(bars) else {}
    expected = [d.date() for d in pd.date_range(first, last) if is_trading_day(d.date())]
    missing = [d for d in expected if d not in days]
    thin = [d for d in expected if d in days and days[d] < regular_slots(d) * 60 / 78]
    return {"sessions": len(days), "missing": missing, "thin": thin}
