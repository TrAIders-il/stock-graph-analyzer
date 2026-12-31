"""What each ticker follows: filled for new and existing accounts, never guessed."""
import pytest

from stockanalyzer import etf_links, setup_bots, swingwatch, virtualbook
from stockanalyzer.setups import harness

NAMES = {
    "SNXX": ["Tradr 2X Long SNDK Daily ETF"], "SNDQ": ["T-Rex 2X Inverse SNDK Daily Target ETF"],
    "SNDK": [], "SPY": ["SPDR S&P 500 ETF Trust"], "ODD": ["Some Leveraged Metals Fund"],
    "ODDS": ["Direxion Daily Metals Bear 2X Shares"],
}


@pytest.fixture()
def names(monkeypatch):
    calls = []

    def look(ticker):
        calls.append(ticker)
        return NAMES[ticker]                     # KeyError: Yahoo could not say
    monkeypatch.setattr(etf_links, "_NAME_LOOKUP", look)
    return calls


def _links(owner):
    return {x.etf: (x.underlying, x.leverage, x.source) for x in etf_links.load(user_id=owner)}


def _buy(owner, ticker, trader="sb-mkt"):
    return virtualbook.open_position(ticker=ticker, trader=trader, entry=100, stop=98, target=104,
                                     user_id=owner)


def test_tracking_a_ticker_stores_what_it_follows(owner, names):
    for ticker in ("snxx", "SNDK", "SPY", "ODD", "SOXL"):
        swingwatch.add(ticker, user_id=owner)
    assert _links(owner) == {
        "SNXX": ("SNDK", 2, "auto"), "SNDK": ("SNDK", 1, "plain"), "SPY": ("SPY", 1, "plain"),
        "ODD": (etf_links.UNKNOWN, 1, "unknown"), "SOXL": ("SOXX", 3, "auto")}
    assert "SOXL" not in names


def test_an_existing_account_is_filled_by_the_worker_and_one_lookup_serves_everybody(owner, names):
    book = [(owner, "SNXX"), (owner, "SNDQ"), (owner, "SNXX")]
    etf_links.prewarm(book)
    etf_links.prewarm(book)
    assert sorted(names) == ["SNDQ", "SNXX"]
    assert _links(owner) == {"SNXX": ("SNDK", 2, "auto"), "SNDQ": ("SNDK", -2, "auto")}


def test_a_held_ticker_nobody_tracks_any_more_is_looked_up_too(owner, names):
    """Without its row it would keep every other ticker out of the bot's book."""
    from stockanalyzer.db.repositories.trades import TradeRepository
    assert _buy(owner, "SNXX") and TradeRepository().held() == [(owner, "SNXX")]
    etf_links.prewarm(TradeRepository().held())
    etf_links.ensure("SPY", user_id=owner)
    assert _links(owner)["SNXX"] == ("SNDK", 2, "auto") and _buy(owner, "SPY")


def test_a_typed_link_always_stays(owner, names):
    etf_links.set_link("SNXX", "OTHER", -1, user_id=owner)
    swingwatch.add("SNXX", user_id=owner)
    assert _links(owner)["SNXX"] == ("OTHER", -1, "user")
    swingwatch.add("ODD", user_id=owner)
    etf_links.set_link("ODD", "GLD", 2, user_id=owner)                 # the owner knows better
    assert _links(owner)["ODD"] == ("GLD", 2, "user")


def test_a_failed_lookup_is_unverified_and_tried_again(owner, names, monkeypatch):
    now = [0.0]
    etf_links.ensure("NEW", user_id=owner, clock=lambda: now[0])
    etf_links.ensure("NEW", user_id=owner, clock=lambda: now[0])
    assert names == ["NEW"] and _links(owner) == {}
    assert etf_links.unverified(etf_links.load(user_id=owner), ["NEW"]) == ["NEW"]
    monkeypatch.setitem(NAMES, "NEW", ["Corgi NBIS 2x Daily"])
    now[0] = etf_links.RETRY_S
    etf_links.ensure("NEW", user_id=owner, clock=lambda: now[0])
    assert _links(owner) == {"NEW": ("NBIS", 2, "auto")}


def test_a_failed_refresh_keeps_the_stored_link(owner, names, monkeypatch):
    etf_links.ensure("SNDQ", user_id=owner)
    etf_links._attempted.clear(), etf_links._found.clear()              # a restart
    monkeypatch.delitem(NAMES, "SNDQ")
    etf_links.ensure("SNDQ", user_id=owner)
    assert _links(owner)["SNDQ"] == ("SNDK", -2, "auto")


@pytest.mark.parametrize("first, second", [("SNXX", "SNDQ"), ("SNDQ", "SNXX"),
                                           ("SNDK", "SNDQ"), ("SNXX", "SNDK")])
def test_tracked_funds_block_the_opposite_fund_and_the_stock_itself(owner, names, first, second):
    for ticker in ("SNXX", "SNDQ", "SNDK", "SPY"):
        swingwatch.add(ticker, user_id=owner)
    assert _buy(owner, first)
    assert _buy(owner, second) is None
    assert _buy(owner, "SPY") and _buy(owner, second, trader="sb-am-bias")


def test_unknown_funds_and_unverified_tickers_stand_aside(owner, names):
    for ticker in ("ODD", "ODDS", "SNDK"):
        etf_links.ensure(ticker, user_id=owner)
    assert _buy(owner, "ODD") and _buy(owner, "ODDS") is None
    assert setup_bots.reference("ODDS", owner) == {"reference_required": True, "ref_leverage": -1}
    assert setup_bots.reference("SNDK", owner) == {}
    assert setup_bots.reference("NEVER", owner) == {"reference_required": True}
    # the replay's loader draws the same line
    assert harness.load_ref("SNDK") is None
    assert harness.load_ref("ODD")["missing"] and harness.load_ref("NEVER")["missing"]


@pytest.mark.parametrize("first, second", [
    ("SNDK", "NEVER"), ("NEVER", "SNDK"),        # nobody could look NEVER up
    ("SNDK", "ODD"), ("ODD", "SNDK"),            # a geared fund that does not say what it follows
    ("NEVER", "ELSE")])
def test_a_bot_never_holds_an_unknown_exposure_beside_another(owner, names, first, second):
    """NEVER could be SNDK's inverse. Alone it may be held; together nobody can tell."""
    for ticker in ("SNDK", "ODD", "NEVER", "ELSE"):
        etf_links.ensure(ticker, user_id=owner)
    held = _buy(owner, first)
    assert held and _buy(owner, second) is None
    assert _buy(owner, second, trader="sb-am-bias")                 # another bot, its own account
    virtualbook.close_position(held["id"], 101, user_id=owner)
    assert _buy(owner, second)                                      # nothing beside it any more


def test_the_link_a_position_was_bought_under_still_counts(owner, names):
    for ticker in ("SNXX", "SNDK", "SPY"):
        etf_links.ensure(ticker, user_id=owner)
    assert _buy(owner, "SNXX")
    etf_links.remove_link("SNXX", user_id=owner)
    assert _buy(owner, "SNDK") is None and _buy(owner, "SPY")


def test_an_unverified_ticker_is_on_no_side_of_the_market():
    import pandas as pd
    from stockanalyzer.setups.base import market_agrees
    from tests.test_setup_bots import DAY
    idx = pd.date_range(f"{DAY} 09:30", periods=12, freq="5min", tz="America/New_York")
    bars = pd.DataFrame(dict(open=10.0, high=10.2, low=9.9, close=10.1, volume=1000.0), index=idx)
    now = idx[-1] + pd.Timedelta(minutes=5, seconds=5)
    agrees = [market_agrees(setup_bots.live_context(bars, None, None, now, market=bars, **ref))
              for ref in ({}, {"reference_required": True, "ref_leverage": -2.0},
                          {"reference_required": True})]
    assert agrees == [True, False, False]


def test_a_fund_filed_as_a_share_is_still_a_fund():
    """Yahoo, 2026-12-30: ANTC and ANTQ are EQUITY there, and one is the opposite of the other."""
    def info(kind, name):
        return {"quoteType": kind, "longName": name, "shortName": name}
    long, short = (etf_links.classify(t, etf_links.fund_names(info("EQUITY", f"Defiance 2X ANT {side} Daily ETF"))[1])
                   for t, side in (("ANTC", "Long"), ("ANTQ", "Short")))
    assert (long.underlying, long.leverage) == ("ANT", 2.0) and (short.underlying, short.leverage) == ("ANT", -2.0)
    assert etf_links.related_held([long, short], "ANTQ", ["ANTC"])
    assert etf_links.fund_names(info("EQUITY", "Netflix, Inc.")) == ("EQUITY", [])
    assert etf_links.fund_names({"quoteType": "ETF"}) == ("", []) == etf_links.fund_names({})
