"""The bars behind the parity evidence (``scripts/parity_archive.py``). Yahoo forgets, the archive
doesn't, and it never exchanges a bar for another one unseen."""
from __future__ import annotations

import os
import pickle

import numpy as np
import pandas as pd
import pytest

from scripts import algo_evidence as proof, live_parity as lp, parity_archive as archive
from stockanalyzer import replay, sectors
from stockanalyzer.analysis.asof import trading_days
from stockanalyzer.data.schema import Timeframe as T

ET = "America/New_York"
WEEK = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
NOON = pd.Timestamp("2026-12-08 12:00", tz=ET)


def _bars(index):
    """Bars that depend on their time alone, so two downloads of one bar agree."""
    since = index.tz_localize("UTC") if index.tz is None else index
    px = 100 + np.sin((since - pd.Timestamp(0, tz="UTC")).total_seconds().to_numpy() / 7e4)
    return pd.DataFrame({"open": px, "high": px + .4, "low": px - .5, "close": px + .1, "volume": 1000.0}, index=index)


def _intraday(days, minutes):
    parts = [pd.date_range(f"{d} 09:30", periods=390 // minutes, freq=f"{minutes}min", tz=ET) for d in days]
    return _bars(parts[0].append(parts[1:]) if len(parts) > 1 else parts[0])


def _download(days, first="2025-12-01"):
    """What ``replay.load_history`` returns after the last of ``days``; daily bars go back to ``first``."""
    i5, daily = _intraday(days, 5), _bars(pd.bdate_range(first, days[-1]))
    weekly = daily.groupby(daily.index - pd.to_timedelta(daily.index.weekday, unit="D")).agg(
        dict(open="first", high="max", low="min", close="last", volume="sum"))
    sessions = trading_days(i5)
    return {"i5": i5, "i30": _intraday(days, 30), "days": sessions,
            "daily": {T.M6: daily, T.Y1: daily, "2Y": daily, T.Y5: weekly},
            "prev_close": {d: float(daily["close"][daily.index < d].iloc[-1]) for d in sessions},
            "sector": {"SOXX": (i5.copy(), daily)}}


def _keep(folder, days, asof, hist=None, minutes=None, **kw):
    return archive.keep(folder, "ABC", hist or _download(days, **kw),
                        _intraday(days, 1) if minutes is None else minutes, pd.Timestamp(asof, tz=ET))


def _read(folder):
    return lp._load(folder, "ABC")


def test_two_downloads_add_up_and_a_third_one_changes_nothing(tmp_path):
    """The old loader kept only the second: Monday and Tuesday were gone."""
    _keep(tmp_path, WEEK[:3], "2026-12-10 08:00")
    got = _keep(tmp_path, WEEK[2:], "2026-12-12 08:00", first="2025-12-03")    # the window moved, also in the weekly chart
    assert got["conflicts"] == 0 and (got["added"]["i5"], got["added"]["i1"]) == (2 * 78, 2 * 390)
    kept = _read(tmp_path)
    pd.testing.assert_frame_equal(kept["i5"], _intraday(WEEK, 5), check_freq=False)
    pd.testing.assert_frame_equal(kept["i1"], _intraday(WEEK, 1), check_freq=False)
    pd.testing.assert_frame_equal(kept["sector"]["SOXX"][0], _intraday(WEEK, 5), check_freq=False)
    assert [f"{d:%Y-%m-%d}" for d in kept["days"]] == WEEK and all(kept["prev_close"][d] for d in kept["days"])
    assert lp.minute_coverage(kept["i5"], kept["i1"], WEEK) == {"complete": 5}
    before = proof.data_id(tmp_path)
    again = _keep(tmp_path, WEEK[2:], "2026-12-12 09:00", first="2025-12-03")
    assert set(again["added"].values()) == {0} and proof.data_id(tmp_path) == before
    assert archive.conflicts(tmp_path) == []


def test_a_bar_with_new_values_is_reported_and_never_replaced(tmp_path):
    _keep(tmp_path, WEEK[:3], "2026-12-10 08:00")
    was = _read(tmp_path)["i5"].loc[NOON]
    changed = _download(WEEK[1:4])
    changed["i5"].loc[NOON, ["close", "volume"]] = [100.2, 7.0]
    assert _keep(tmp_path, WEEK[1:4], "2026-12-11 08:00", changed)["conflicts"] == 1
    kept = _read(tmp_path)
    pd.testing.assert_series_equal(kept["i5"].loc[NOON], was)
    assert f"{kept['days'][-1]:%Y-%m-%d}" == WEEK[3]                    # what was new still came in
    [clash] = archive.conflicts(tmp_path)
    assert (clash["symbol"], clash["frame"], clash["t"]) == ("ABC", "i5", NOON.isoformat())
    assert clash["kept"] == was[archive.COLUMNS].tolist() and clash["offered"][3:] == [100.2, 7.0]
    # The same answer again is no news. Another one is.
    assert _keep(tmp_path, WEEK[1:4], "2026-12-11 09:00", changed)["conflicts"] == 0
    changed["i5"].loc[NOON, "volume"] = 8.0
    assert _keep(tmp_path, WEEK[1:4], "2026-12-11 10:00", changed)["conflicts"] == 1
    assert len(archive.conflicts(tmp_path)) == 2


def test_a_partial_download_takes_nothing_away(tmp_path):
    _keep(tmp_path, WEEK[:3], "2026-12-10 08:00")
    poor = _download(WEEK[1:4])
    poor["i5"] = poor["i5"].drop(poor["i5"].loc["2026-12-08 11:00":"2026-12-08 13:00"].index)
    minutes = _intraday(WEEK[3:4], 1).iloc[:100]                        # one day, and not all of it
    got = _keep(tmp_path, None, "2026-12-11 08:00", poor, minutes)
    assert (got["added"]["i5"], got["added"]["i1"], got["conflicts"]) == (78, 100, 0)
    kept = _read(tmp_path)
    pd.testing.assert_frame_equal(kept["i5"], _intraday(WEEK[:4], 5), check_freq=False)
    assert lp.minute_coverage(kept["i5"], kept["i1"], WEEK[:4]) == {"complete": 3, "partial": 1}
    # The rest of that day may still come.
    assert _keep(tmp_path, WEEK[3:4], "2026-12-11 20:00")["added"]["i1"] == 290


def test_a_day_that_is_not_over_stays_out(tmp_path):
    """A forming bar would be contradicted by the next download, and the archive would keep it."""
    early = _download(WEEK[:3])
    for k in ("i5", "i30"):
        early[k] = early[k][early[k].index <= pd.Timestamp(f"{WEEK[2]} 11:00", tz=ET)]
        early[k].iloc[-1, 3:] = [100.7, 1.0]                            # half a bar
    # The app's cache may serve a daily frame from Tuesday afternoon: its last bar was forming too.
    stale = _bars(pd.bdate_range("2025-12-01", WEEK[1]))
    stale.iloc[-1, 3:] = [100.7, 1.0]
    early["daily"][T.Y1] = stale
    _keep(tmp_path, None, f"{WEEK[2]} 11:02", early, _intraday(WEEK[:3], 1).iloc[:-300])
    assert [f"{d:%Y-%m-%d}" for d in _read(tmp_path)["days"]] == WEEK[:2]
    assert _keep(tmp_path, WEEK[:4], "2026-12-11 08:00")["conflicts"] == 0
    kept = _read(tmp_path)
    pd.testing.assert_frame_equal(kept["i5"], _intraday(WEEK[:4], 5), check_freq=False)
    assert kept["daily"][T.Y1].index[-1] == pd.Timestamp(WEEK[2])


def test_a_split_is_refused_whole(tmp_path):
    _keep(tmp_path, WEEK[:3], "2026-12-10 08:00")
    before = proof.data_id(tmp_path)
    halved = _download(WEEK[1:4])
    halved["i5"][["open", "high", "low", "close"]] /= 2
    with pytest.raises(ValueError, match="after a split"):
        _keep(tmp_path, WEEK[1:4], "2026-12-11 08:00", halved)
    assert proof.data_id(tmp_path) == before


def test_a_snapshot_stays_as_it_was(tmp_path):
    _keep(tmp_path, WEEK[:3], "2026-12-10 08:00")
    first = archive.freeze(tmp_path)
    files = proof.data_id(first)
    assert files == proof.data_id(tmp_path) and first.name == proof.digest(files)[:16]
    assert archive.freeze(tmp_path) == first == archive.freeze(first)      # one content, one copy
    _keep(tmp_path, WEEK[1:4], "2026-12-11 08:00")
    second = archive.freeze(tmp_path)
    assert second != first and proof.data_id(first) == files
    assert len(_read(first)["days"]) == 3 and len(_read(second)["days"]) == 4
    with pytest.raises(ValueError, match="never changes"):
        _keep(first, WEEK[1:4], "2026-12-11 08:00")
    (first / "ABC.minutes").write_bytes(b"other bars")
    with pytest.raises(ValueError, match="was changed"):
        archive.freeze(first)


def test_a_folder_from_before_the_archive_is_copied_and_then_merged(tmp_path):
    """Saved while Wednesday was still running, as the old loader did."""
    old = _download(WEEK[:3])
    old["i5"] = old["i5"][old["i5"].index <= pd.Timestamp(f"{WEEK[2]} 11:00", tz=ET)].copy()
    old["i5"].iloc[-1, 3:] = [100.7, 1.0]
    minutes = _intraday(WEEK[:3], 1).iloc[:-300]
    saved = pd.Timestamp(f"{WEEK[2]} 11:02", tz=ET).timestamp()
    for name, x in (("ABC.pkl", old), ("ABC.minutes", minutes)):
        (tmp_path / name).write_bytes(pickle.dumps(x))
        os.utime(tmp_path / name, (saved, saved))
    before = proof.data_id(tmp_path)
    copy = archive.adopt(tmp_path)
    assert proof.data_id(copy) == before
    assert _keep(tmp_path, WEEK[1:4], "2026-12-11 08:00")["conflicts"] == 0
    pd.testing.assert_frame_equal(_read(tmp_path)["i5"], _intraday(WEEK[:4], 5), check_freq=False)
    assert archive.adopt(tmp_path) is None and proof.data_id(copy) == before


def test_the_loader_keeps_what_it_can_and_says_what_failed(tmp_path, monkeypatch, capsys):
    def history(ticker):
        if ticker == "BAD":
            raise RuntimeError("no 5m data")
        return _download(WEEK[:3])

    def minutes(ticker):
        if ticker == "XYZ":
            raise ValueError("Yahoo sent no 1-minute bars")
        return _intraday(WEEK[:3], 1)
    monkeypatch.setattr(replay, "load_history", history)
    monkeypatch.setattr(lp, "yf_minutes", minutes)
    monkeypatch.setattr(sectors, "BENCHMARKS", {})
    assert lp.main(["load", "ABC", "BAD", "XYZ", "--hist", str(tmp_path)]) == 1
    out, err = capsys.readouterr()
    assert "ABC: 3 sessions kept, 3 with every minute" in out and "XYZ: 3 sessions kept, 0 with every minute" in out
    assert "NOT MERGED BAD" in err and "NOT MERGED XYZ, 1-minute bars" in err
    assert (tmp_path / "QQQ.pkl").exists() and not (tmp_path / "BAD.pkl").exists()
    assert lp.main(["load", "ABC", "--hist", str(tmp_path)]) == 0
