"""The decision log: counts what the worker saw, and can never get in its way."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from stockanalyzer import decisionlog as dl
from stockanalyzer import radar_worker, virtualbook
from stockanalyzer.setups import orb
from stockanalyzer.ui import activity
from stockanalyzer.version import release
from tests.test_rangereport import MON, TUE, et


@pytest.fixture(autouse=True)
def empty_log(monkeypatch):
    monkeypatch.setattr(dl, "_entries", {})
    monkeypatch.setattr(dl, "_scans", [])


def rows(owner):
    return {(r["bot"], r["day"]): r for r in activity._REPO.decisions(owner, MON, TUE)}


def test_a_day_becomes_one_row_with_counted_reasons(owner):
    for minute in range(10, 13):
        dl.note(owner, "aaa", "bot-gap-mgd", dl.NO_SIGNAL, f"volume 0.{minute}x under 1.5x",
                et(MON, f"10:{minute}"))
    dl.flush()
    dl.note(owner, "AAA", "bot-gap-mgd", dl.OPENED, "opened", et(MON, "10:20"))
    dl.note(owner, "AAA", "bot-gap-mgd", dl.BLOCKED, dl.TAKEN, et(MON, "10:21"))
    dl.note(owner, "AAA", "bot-gap-mgd", dl.NO_SIGNAL, "no gap", et(TUE, "10:20"))
    dl.flush()
    dl.flush()                                          # nothing new, nothing counted twice
    saved = rows(owner)
    assert len(saved) == 2
    mon = saved["bot-gap-mgd", MON]
    assert mon["counts"] == {"volume #x under #x": 3, "opened": 1, dl.TAKEN: 1}
    assert mon["stage"] == "opened" and mon["reason"] == dl.TAKEN
    assert (mon["first_ts"], mon["last_ts"]) == (et(MON, "10:10"), et(MON, "10:21"))


def test_reasons_are_capped(owner):
    for i in range(dl.MAX_REASONS + 10):
        dl.note(owner, "AAA", "b", dl.NO_SIGNAL, "reason " + "x" * i, et(MON, "10:00"))
    dl.flush()
    counts = rows(owner)["b", MON]["counts"]
    assert len(counts) == dl.MAX_REASONS + 1 and counts["other"] == 10


def test_a_failed_save_is_kept_and_nothing_raises(owner, monkeypatch):
    def broken():
        raise RuntimeError("database is away")

    monkeypatch.setattr(dl.time, "time", lambda: et(MON, "10:05"))
    with monkeypatch.context() as m:
        m.setattr(dl, "session_scope", broken)
        dl.note(owner, "AAA", "b", dl.NO_SIGNAL, "no gap", et(MON, "10:00"))
        dl.scan(0, et(MON, "10:00"))
        dl.flush()
    dl.note(owner, "AAA", "b", dl.NO_SIGNAL, "no gap", et(MON, "10:01"))
    dl.flush()
    row = rows(owner)["b", MON]
    assert row["counts"] == {"no gap": 2} and row["first_ts"] == et(MON, "10:00")
    assert activity._REPO.sessions(MON, MON)[0]["scans"] == 1
    dl.note(owner, "AAA", "b", "nonsense", "x")                       # bad stage
    dl.note(owner, "AAA", "b", dl.NO_SIGNAL, lambda: 1 / 0)           # bad reason
    dl.note(None, None, "b", dl.NO_SIGNAL, "x")


def test_one_deleted_user_blocks_nobody(owner, monkeypatch):
    save = dl._save_entries

    def picky(user_id, day, entries):
        if user_id == "gone":
            raise RuntimeError("no such user")
        save(user_id, day, entries)

    monkeypatch.setattr(dl, "_save_entries", picky)
    for user in ("gone", owner):
        dl.note(user, "AAA", "b", dl.NO_SIGNAL, "no gap", et(MON, "10:00"))
    dl.flush()
    assert len(rows(owner)) == 1 and dl._entries == {}                # that day is long over


def test_worker_time_and_gaps(owner):
    def stretch(first, last, step=60):
        for ts in range(int(et(MON, first)), int(et(MON, last)) + 1, step):
            dl.scan(0, ts)

    stretch("09:00", "11:00")
    dl.flush()
    stretch("12:00", "16:10")                           # an hour away, saved in two flushes
    dl.scan(2, et(MON, "16:11"))
    dl.flush()
    row, = activity._REPO.sessions(MON, MON)
    assert row["longest_gap_s"] == 3600 and row["covered_s"] == 5.5 * 3600
    assert row["failures"] == 2 and row["release"] == release()
    health = activity.health_rows([row], MON, MON, TUE)[0]
    assert health["state"] == "gaps" and health["covered"] == 85


def test_every_cycle_is_a_scan():
    def analyze(ticker):
        if ticker == "BAD":
            raise RuntimeError("no data")

    radar_worker.run_cycle(SimpleNamespace(list_assignments=lambda: [("u", "AAA"), ("u", "BAD")]),
                           analyze=analyze, process=lambda *a: None, asof=datetime(2026, 12, 7, 10, 30))
    assert [failures for _, failures in dl._scans] == [1]


def test_a_late_start_counts_as_away_since_the_open(owner):
    dl.scan(0, et(MON, "10:30"))
    dl.scan(0, et(MON, "10:31"))
    dl.flush()
    row, = activity._REPO.sessions(MON, MON)
    assert (row["longest_gap_s"], row["covered_s"]) == (3600, 60)


# ----------------------------------------------------------------------------- in the worker
@pytest.fixture()
def worker(owner, monkeypatch):
    """The real bot runner on one ticker, with a Gap-and-Go verdict of our choice."""
    monkeypatch.setattr(radar_worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    monkeypatch.setattr(radar_worker, "_price_of", lambda result: 100.0)
    monkeypatch.setattr(radar_worker, "_intraday_frame", lambda reports: None)
    monkeypatch.setattr(radar_worker, "_gap_snapshot", lambda *a: {"setup": "gap_and_go_orb"})
    monkeypatch.setattr(radar_worker, "_plan_snapshot", lambda *a: {"setup": "pullback"})
    monkeypatch.setattr(radar_worker, "_is_extended", lambda plan: False)
    monkeypatch.setattr(radar_worker.scored_bots, "live_verdict", lambda *a: None)
    plan = SimpleNamespace(actionable=True, go=False, score=63, kind="immediate", entry=100.0, stop=95.0,
                           target1=110.0, trigger=None)

    def run(fired, target=110.0, reason="volume 0.8x"):
        monkeypatch.setattr(orb, "gap_and_go_signal", lambda *a: SimpleNamespace(
            fired=fired, reason=reason, entry=100.0, stop=95.0, target=target, rvol=2.0))
        return radar_worker.run_automatic_bots(owner, "AAA", plan, SimpleNamespace(reports={"d": 1}),
                                               object(), datetime(2026, 12, 7, 10, 30))
    return run


def _today(owner):
    dl.flush()
    now = dl._day(dl.time.time())
    return {r["bot"]: r for r in activity._REPO.decisions(owner, now, now)}


def test_the_worker_says_why_each_bot_stood_aside(worker, owner):
    assert worker(False) == []
    assert worker(True, target=100.5) == []             # the fee takes the profit
    trade, = worker(True)
    assert worker(True) == []                           # already open
    saved = _today(owner)
    assert saved["bot-gap-mgd"]["counts"] == {"volume #x": 1, dl.FEE: 1, "opened": 1, dl.TAKEN: 1}
    assert saved["bot-gap-mgd"]["stage"] == "opened"
    assert saved["bot-GO"]["counts"] == {"the plan is not a GO": 4}
    assert saved["bot-70"]["counts"] == {"score under #": 4}
    assert trade["release"] == release()
    assert virtualbook.load(user_id=owner)[0]["release"] == release()


def test_a_broken_log_changes_no_trade(worker, monkeypatch):
    class Broken:
        def __enter__(self):
            raise RuntimeError("broken")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(dl, "_lock", Broken())
    assert worker(False) == []
    assert [t["trader"] for t in worker(True)] == ["bot-gap-mgd"]


@pytest.mark.parametrize("plan, bot, extended, why", [
    (dict(actionable=False, kind="no_trade"), "bot-GO", False, "not actionable"),
    (dict(actionable=True), "bot-GO", True, "extended"),
    (dict(actionable=True, go=True), "bot-70", False, "belongs to bot-GO"),
    (dict(actionable=True, go=False, kind="breakout_wait"), "bot-70", False, "waits for a breakout"),
])
def test_swing_reasons(plan, bot, extended, why):
    assert why in dl.swing_reason(SimpleNamespace(**plan), bot, extended)
