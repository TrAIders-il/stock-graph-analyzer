"""Range reports: the days add up to the trades, and every split adds up to the total."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from stockanalyzer import dailyreport as dr
from stockanalyzer import portfoliobots, virtualbook
from stockanalyzer import rangereport as rr

MON, TUE, WED, THU, FRI = (date(2026, 12, 7) + timedelta(days=i) for i in range(5))


def et(day: date, clock: str) -> float:
    return pd.Timestamp(f"{day} {clock}").tz_localize(dr.ET).timestamp()


def at(day: date, clock: str) -> datetime:
    return pd.Timestamp(et(day, clock), unit="s", tz="UTC").to_pydatetime()


def trade(owner, ticker, bot, opened, closed=None, price=None, setup="pullback", score=72,
          reason="target_hit", entry=100.0):
    row = virtualbook.open_position(ticker=ticker, trader=bot, entry=entry, stop=entry * .95,
                                    target=entry * 1.1, now=opened, user_id=owner,
                                    snapshot={"setup": setup, "score": score})
    if closed:
        virtualbook.close_position(row["id"], price, reason, closed, user_id=owner)
    return row["id"]


CLOSES = {MON: {"AAA": 101.0, "HLD": 99.0}, TUE: {"AAA": 104.0, "HLD": 98.0},
          WED: {"AAA": 103.0, "HLD": 97.0}, THU: {"HLD": 102.0}, FRI: {"HLD": 103.0}}


@pytest.fixture()
def book(owner):
    trade(owner, "AAA", "bot-GO", et(MON, "10:00"), et(THU, "11:00"), 108.0)         # a swing
    trade(owner, "HLD", "bot-70", et(MON, "11:00"))                                  # still held
    trade(owner, "CCC", "bot-gap-mgd", et(TUE, "09:50"), et(TUE, "10:30"), 95.0, "gap", None,
          "stop_hit")
    trade(owner, "DDD", "bot-gap-mgd", et(WED, "10:10"), et(WED, "12:00"), 106.0, "gap", None)
    trade(owner, "DDD", "xfade-chop", et(WED, "10:10"), et(WED, "12:00"), 106.0, "gap", None)
    dr.write_due(at(FRI, "16:31"), lambda tickers: CLOSES)
    return owner


def test_the_days_add_up_to_the_trades(book):
    rng = rr.load(MON, FRI, user_id=book)
    total = rr.measure(rng.rows, rng.ledger)
    # each trade less $5 fees and $1 execution: AAA +74, CCC -56, DDD +54 twice; HLD +27
    # (only its buy paid: $2.50 and $0.50)
    assert total["range_usd"] == pytest.approx(74 + 27 - 56 + 54 + 54)
    assert rr.mismatch(rng) == 0
    days = rr.daily(rng)
    assert [d["day"] for d in days] == [MON, TUE, WED, THU, FRI]
    assert sum(d["usd"] for d in days) == pytest.approx(total["range_usd"])
    assert days[-1]["total_usd"] == pytest.approx(total["range_usd"])
    # each day is what the daily report of that day says
    for d in days:
        assert d["usd"] == pytest.approx(dr.report(d["day"], user_id=book)["totals"]["day_usd"], abs=.02)
    assert total["account_usd"] == 40_000 and total["fees_usd"] == 22.5
    assert total["drag_usd"] == 4.5 and total["drag_unknown"] == 0
    assert days[1]["worst"] == "bot-gap-mgd" and days[2]["wins"] == 2


@pytest.mark.parametrize("dimension", rr.DIMENSIONS)
def test_every_split_adds_up_to_the_total(book, dimension):
    rng = rr.load(MON, FRI, user_id=book)
    total, parts = rr.measure(rng.rows, rng.ledger), rr.split(rng, dimension)
    for key in ("range_usd", "closed", "opened", "fees_usd", "drag_usd", "gross_usd"):
        assert sum(p[key] for p in parts.values()) == pytest.approx(total[key])
    cells = rr.grid(rng, dimension, "bot", "range_usd")
    assert cells.sum().sum() == pytest.approx(total["range_usd"])


def test_the_percent_grid_is_each_cells_own_percent(book):
    rng = rr.load(MON, FRI, user_id=book)
    cells = rr.grid(rng, "ticker", "bot", "range_pct")
    # DDD by bot-gap-mgd: +$54 out of that one bot's $10,000
    assert cells.loc["DDD", "bot-gap-mgd"] == pytest.approx(0.54)
    assert pd.isna(cells.loc["DDD", "bot-GO"])
    assert rr.MEASURES["range_pct"] == "Result %"


def test_fees_as_a_share_of_the_result_before_them(book):
    rng = rr.load(MON, FRI, user_id=book)
    total = rr.measure(rng.rows, rng.ledger)
    assert total["gross_usd"] == pytest.approx(153 + 22.5 + 4.5)     # net, fees, execution
    assert total["fee_share"] == round(22.5 / 180 * 100)
    parts = rr.split(rng, "ticker")
    assert sum(p["gross_usd"] for p in parts.values()) == pytest.approx(total["gross_usd"])
    assert parts["CCC"]["gross_usd"] < 0 and parts["CCC"]["fee_share"] is None
    empty = rr.measure(rng.rows.iloc[:0], rng.ledger.iloc[:0])
    assert empty["gross_usd"] == 0 and empty["fee_share"] is None


def test_a_range_starts_from_the_close_before_it(book):
    wed = rr.load(WED, WED, user_id=book)
    aaa = wed.rows.set_index("ticker").loc["AAA"]
    assert aaa["range_usd"] == pytest.approx(-10) and aaa["carried"]
    halves = [rr.load(a, b, user_id=book) for a, b in ((MON, TUE), (WED, FRI))]
    whole = rr.load(MON, FRI, user_id=book)
    assert sum(rr.measure(h.rows, h.ledger)["range_usd"] for h in halves) == pytest.approx(
        rr.measure(whole.rows, whole.ledger)["range_usd"])


def test_a_missing_close_is_unknown_and_lands_on_the_next_day(owner):
    trade(owner, "HLD", "bot-70", et(MON, "11:00"))
    rows = dr._REPOSITORY.positions(owner, dr.day_bounds(MON)[0], dr.day_bounds(WED)[1])
    rng = rr.build(rows, MON, WED, {MON: {"HLD": 101.0}, WED: {"HLD": 105.0}})
    days = rr.daily(rng)
    assert days[1]["unknown"] == 1 and days[1]["usd"] == 0
    assert days[2]["usd"] == pytest.approx(40)
    assert rr.measure(rng.rows, rng.ledger)["range_usd"] == pytest.approx(47)
    # carried in with no price before the range: that part is unknown, never invented
    late = rr.build(rows, TUE, TUE, {TUE: {"HLD": 105.0}})
    assert late.rows["range_usd"].isna().all() and rr.attention(late)


def test_quality_is_judged_per_idea_and_small_samples_say_so(book):
    rng = rr.load(MON, FRI, user_id=book)
    total = rr.measure(rng.rows, rng.ledger)
    assert (total["closed"], total["ideas"]) == (4, 3)          # DDD is one idea, two bots
    assert total["win_rate"] == 75 and total["early"]
    # AAA and DDD won, CCC lost: 2 of 3 ideas, on three days
    assert total["idea_win_rate"] == 67 and total["win_low"] < 21 and total["win_high"] > 94
    assert total["profit_factor"] == pytest.approx(182 / 56, abs=.01)
    assert rr.worst_fall([10, -30, 5, -10, 50]) == -35
    assert rr.losing_streaks([True, False, False, True, False]) == (2, 1)


def test_the_likely_range_counts_days_not_ideas():
    assert rr.likely_range([], []) is None and rr.likely_range([True] * 9, ["d"] * 9) is None
    days = [d for d in range(20) for _ in range(3)]
    alike = rr.likely_range([d % 2 == 0 for d in days], days)              # a day wins or loses whole
    mixed = rr.likely_range([i % 2 == 0 for i in range(60)], days)
    assert alike[1] - alike[0] > 1.5 * (mixed[1] - mixed[0])
    # whole days alone carry the information: the same range as one idea per day
    single = rr.likely_range([d % 2 == 0 for d in range(20)], range(20))
    assert alike == pytest.approx(single, abs=1)
    low, high = rr.likely_range([True] * 12, [d // 3 for d in range(12)])   # 12 wins on 4 days
    assert low < 50 and high == 100


def test_filters(book):
    rng = rr.load(MON, FRI, user_id=book)
    f = rr.Filters(setups=("gap",), result="won")
    assert set(rng.filtered(f).rows["bot"]) == {"bot-gap-mgd", "xfade-chop"}
    assert rr.Filters.from_dict({**f.to_dict(), "old_key": 1}) == f
    none = rng.filtered(rr.Filters(tickers=("ZZZ",)))
    assert rr.measure(none.rows, none.ledger)["closed"] == 0
    assert len(rr.daily(none)) == 5 and rr.split(none, "bot") == {} and rr.attention(none) == []


def test_periods():
    sun = date(2026, 12, 27)
    assert rr.preset("This week", sun) == (date(2026, 12, 21), sun)
    assert rr.preset("Last week", sun) == (date(2026, 12, 14), date(2026, 12, 20))
    assert rr.preset("Yesterday", sun)[0] == date(2026, 12, 24)
    assert rr.preset("Last 5 days", sun)[0] == date(2026, 12, 18)        # Christmas is closed
    assert rr.preset("Last month", sun) == (date(2026, 11, 1), date(2026, 11, 30))
    assert rr.previous_period(MON, FRI) == (date(2026, 11, 30), date(2026, 12, 4))


def test_weeks_and_months_are_sums_of_days(book):
    days = rr.daily(rr.load(date(2026, 11, 30), FRI, user_id=book))
    weeks = rr.periods(days, "week")
    assert [w["week"] for w in weeks] == ["2026-11-30", "2026-12-07"]
    assert sum(w["usd"] for w in weeks) == pytest.approx(days[-1]["total_usd"])
    assert [m["month"] for m in rr.periods(days, "month")] == ["2026-11", "2026-12"]


def test_backfill_writes_the_old_days_once(owner):
    trade(owner, "HLD", "bot-70", et(MON, "11:00"))
    now, asked = at(date(2026, 12, 23), "16:31"), []

    def closes(tickers, since):
        asked.append((tickers, since))
        return CLOSES

    assert dr.backfill(now, lambda *a: {}) == 0                 # no prices: try again later
    assert dr._REPOSITORY.saved_days(owner) == set()
    assert dr.backfill(now, closes) == 8                        # Dec 7 .. 16; the rest are recent
    assert asked == [(["HLD"], date(2026, 12, 4))]
    assert dr.report(TUE, user_id=owner)["totals"]["day_usd"] == pytest.approx(-10)
    assert dr.backfill(now, closes) == 0


def test_closes_are_as_traded_before_a_split():
    days = pd.bdate_range("2026-12-07", periods=3)
    close = pd.DataFrame({"A": [25.0, 26.0, 27.0], "B": [5.0, 5.0, 5.0]}, index=days)
    splits = pd.DataFrame({"A": [0.0, 4.0, 0.0], "B": [0.0, 0.0, 0.0]}, index=days)
    out = dr.as_traded(close, splits)
    assert out["A"].tolist() == [100.0, 26.0, 27.0] and out["B"].tolist() == [5.0] * 3


def test_portfolio_bots_over_a_range():
    st = portfoliobots.seed_state("rebound_select_50")
    account = {"name": "Rebound", "last_day": st["last_day"], "state": st}
    week = rr.portfolio_range(account, MON, FRI)
    parts = [dr.portfolio_day(account, d)["day_usd"] for d in (MON, TUE, WED, THU, FRI)]
    assert week["usd"] == pytest.approx(sum(parts), abs=.03)
    assert {t["ticker"] for t in week["closed"]} >= {"BA", "GEV", "CIEN"}
    assert rr.portfolio_range(account, date(2026, 9, 1), date(2026, 9, 5)) is None


def test_saved_views(owner):
    repo = dr._REPOSITORY
    repo.save_view(owner, "gaps", {"bots": ["bot-gap-mgd"]})
    repo.save_view(owner, "gaps", {"bots": []})
    assert repo.views(owner) == {"gaps": {"bots": []}}
    repo.delete_view(owner, "gaps")
    assert repo.views(owner) == {}


def _page(owner, **state):
    from streamlit.testing.v1 import AppTest

    def script(user_id):
        from stockanalyzer.ui.reports import render_reports
        render_reports(user_id)

    app = AppTest.from_function(script, args=(owner,))
    app.session_state["rr_period"] = "Custom"
    app.session_state["rr_dates"] = (MON, FRI)
    for key, value in state.items():
        app.session_state[key] = value
    app.run(timeout=60)
    assert not app.exception, app.exception
    return app


@pytest.mark.parametrize("section", ["Overview", "Bots", "Tickers", "Explore", "Trades", "Quality",
                                     "Not traded", "Health", "One day"])
def test_every_section_renders(book, section):
    app = _page(book, rr_section=section)
    if section not in ("One day", "Not traded", "Health"):
        shown = {m.label: m.value for m in app.metric}
        # closed: +74 -56 +54 +54 out of four trades of $1,000
        assert shown["Net profit"] == "$126.00" and shown["Net % of the trades"] == "+3.15%"
        assert shown["Out of the accounts"] == "+0.38%"
        assert "after $20.00 fees and $4.00 execution" in [m.delta for m in app.metric]


def test_the_page_filters_splits_and_opens_a_saved_view(book):
    app = _page(book, rr_section="Explore", rr_across="bot", rr_bots=["bot-GO"])
    assert app.metric[1].value == "+7.40%"
    dr._REPOSITORY.save_view(book, "gap bot", {"bots": ["bot-gap-mgd"], "period": "Custom"})
    app = _page(book)
    app.selectbox(key="rr_view").set_value("gap bot").run(timeout=60)
    assert not app.exception and app.multiselect(key="rr_bots").value == ["bot-gap-mgd"]
    assert app.metric[0].value == "-$2.00"                       # -56 and +54


def test_choices_survive_a_look_at_one_day(book):
    app = _page(book, rr_bots=["bot-GO"])
    app.session_state["rr_section"] = "One day"
    app.run(timeout=60)
    app.session_state["rr_section"] = "Bots"
    app.run(timeout=60)
    assert not app.exception and app.multiselect(key="rr_bots").value == ["bot-GO"]
    assert app.metric[1].value == "+7.40%"


def test_a_user_without_trades_sees_an_empty_page(owner):
    for section in ("Overview", "Bots", "Tickers", "Explore", "Trades", "Quality", "Not traded",
                    "Health"):
        _page(owner, rr_section=section)


def test_a_trade_tells_its_story(book):
    detail = dr._REPOSITORY.detail(book, dr._REPOSITORY.positions(book, 0, 9e12)[0]["id"])
    assert detail == {"guidance": None, "failed_checks": None, "events": []}
    assert dr._REPOSITORY.detail("someone-else", "x") is None
