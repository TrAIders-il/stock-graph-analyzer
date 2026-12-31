"""Bot on/off switches (stockanalyzer.bot_switches): a switched-off bot opens no new
trade on any entry path, a person is never switched off, and the Info page lists
every live bot with its switch."""
from __future__ import annotations


from stockanalyzer import bot_switches, traders, virtualbook
from stockanalyzer.setups import harness, silver_bullet
from stockanalyzer.ui import info
from tests.test_setup_bots import _done, _result
from tests.test_setups import _hist, _sb_session


def test_every_bot_is_on_until_switched_off(owner):
    assert bot_switches.disabled(user_id=owner) == set()
    assert bot_switches.is_enabled("sb-am-bias", user_id=owner)
    bot_switches.set_enabled("sb-am-bias", False, user_id=owner)
    assert bot_switches.disabled(user_id=owner) == {"sb-am-bias"}
    bot_switches.set_enabled("sb-am-bias", True, user_id=owner)
    assert bot_switches.disabled(user_id=owner) == set()


def test_a_switched_off_bot_may_not_open_but_a_person_always_may(owner):
    for trader in ("sb-am-bias", "me"):
        bot_switches.set_enabled(trader, False, user_id=owner)
    assert virtualbook.has_open("NVDA", "sb-am-bias", user_id=owner)
    assert not virtualbook.has_open("NVDA", "me", user_id=owner)
    assert not virtualbook.has_open("NVDA", "sb-mkt", user_id=owner)   # other bots unaffected
    bot_switches.set_enabled("sb-am-bias", True, user_id=owner)
    assert not virtualbook.has_open("NVDA", "sb-am-bias", user_id=owner)


def test_switches_are_per_user(owner):
    from stockanalyzer.db.models import User
    from stockanalyzer.db.session import session_scope
    with session_scope() as s:
        s.add(User(id="other-user", username="other", password_hash="x"))
    bot_switches.set_enabled("bot-gap-mgd", False, user_id=owner)
    assert not virtualbook.has_open("NVDA", "bot-gap-mgd", user_id="other-user")


def test_open_positions_of_a_switched_off_bot_still_close(owner):
    pos = virtualbook.open_position(ticker="AAA", trader="sb-am-bias", entry=100.0,
                                    stop=98.0, target=104.0, horizon_days=1,
                                    now=1_000_000.0, user_id=owner)
    bot_switches.set_enabled("sb-am-bias", False, user_id=owner)
    [closed] = virtualbook.mark("AAA", 97.0, now=1_000_100.0, user_id=owner)
    assert closed["id"] == pos["id"] and closed["close_reason"] == "stop_hit"


def test_the_radar_worker_skips_a_switched_off_setup_bot(owner, monkeypatch):
    import stockanalyzer.radar_worker as worker
    monkeypatch.setattr(worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    hist = _hist(_sb_session())
    [t] = harness.run_day(hist, 1, [(silver_bullet, silver_bullet.VARIANTS[0])])
    asof = _done(t["signal_t"]).to_pydatetime()
    result = _result(hist, asof)
    result.quote.price = t["entry"]                # the first quote after the signal bar
    bot_switches.set_enabled("sb-am-bias", False, user_id=owner)
    assert worker.run_setup_bots(owner, "SNXX", result, asof) == []
    bot_switches.set_enabled("sb-am-bias", True, user_id=owner)
    assert [r["trader"] for r in worker.run_setup_bots(owner, "SNXX", result, asof)] \
        == ["sb-am-bias"]


def test_switch_rows_list_live_bots_only_with_their_state():
    groups = info.switch_rows({"lvl-52w-s2"})
    day = {r["trader"]: r["on"] for r in groups[traders.DAY]}
    assert day["lvl-52w-s2"] is False and day["sb-am-bias"] is True
    names = {r["trader"] for rows in groups.values() for r in rows}
    assert "me" not in names and not names & traders.RETIRED
    assert {t.name for t in traders.by_category(traders.LONG, live=True)} \
        == {r["trader"] for r in groups[traders.LONG]}


# --------------------------------------------------------------------------- #
# Switch history, added dates, and statistics over the bots that exist now
# --------------------------------------------------------------------------- #
def test_every_real_flip_is_logged_with_its_time(owner):
    bot_switches.set_enabled("sb-mkt", True, user_id=owner)      # already on: no flip
    assert bot_switches.history(user_id=owner) == []
    bot_switches.set_enabled("sb-mkt", False, user_id=owner)
    bot_switches.set_enabled("sb-mkt", False, user_id=owner)     # no change: no flip
    bot_switches.set_enabled("sb-mkt", True, user_id=owner)
    flips = bot_switches.history(user_id=owner)
    assert [(e["trader"], e["enabled"]) for e in flips] == [("sb-mkt", True), ("sb-mkt", False)]
    assert bot_switches.since(user_id=owner)["sb-mkt"]["enabled"] is True
    rows = info.switch_history_rows(flips)
    assert [r["switched"] for r in rows] == ["on", "off"] and rows[0]["bot"] == "sb-mkt"


def test_status_text_says_manual_retired_or_on_off_since():
    from datetime import datetime
    switched = {"sb-mkt": {"enabled": False, "at": datetime(2026, 12, 21, 14, 0)}}
    assert info.status_text("sb-mkt", switched) == "off since 2026-12-21"
    assert info.status_text("xfade-chop", switched) == "on"
    assert info.status_text("bot-gap-fixed", switched) == "retired 2026-11-26"
    assert info.status_text("me", switched) == "manual"
    assert info.status_text("no-such-bot", switched) == "unknown"


def test_every_trader_has_an_added_date_and_retired_ones_a_retired_date():
    assert set(virtualbook.TRADER_RULES) <= set(traders.ADDED)
    for t in traders.registry():
        assert t.added and len(t.added) == 10
        assert (t.retired is not None) == (t.name in traders.RETIRED)
        if t.retired:
            assert t.added < t.retired


def test_split_current_keeps_only_bots_that_exist_now():
    book = [{"trader": "sb-mkt"}, {"trader": "bot-gap-fixed"}, {"trader": "me"},
            {"trader": "renamed-long-ago"}]
    cur, old = traders.split_current(book)
    assert [p["trader"] for p in cur] == ["sb-mkt", "me"]
    assert [p["trader"] for p in old] == ["bot-gap-fixed", "renamed-long-ago"]


def test_algorithm_correctness_can_leave_retired_bots_out(owner):
    for i, trader in enumerate(("bot-gap-fixed", "sb-mkt")):
        virtualbook.open_position(ticker=f"T{i}", trader=trader, entry=100.0, stop=98.0,
                                  target=104.0, horizon_days=1, now=1_000_000.0 + i,
                                  user_id=owner)
        virtualbook.mark(f"T{i}", 97.0, now=1_000_100.0 + i, user_id=owner)
    every = virtualbook.algorithm_correctness(user_id=owner)
    now = virtualbook.algorithm_correctness(user_id=owner, exclude=traders.RETIRED)
    assert every["totals"]["n_ideas"] == 2 and now["totals"]["n_ideas"] == 1
