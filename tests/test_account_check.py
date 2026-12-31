"""One account, three programs that decide what it may hold: the paper book, the replay's
shared account and the broker router. They must refuse the same orders."""
import hashlib
import json
import pickle

import pandas as pd
import pytest

from scripts import account_check as ac, algo_economics as economics, algo_evidence as proof, algo_gate as gate
from scripts.algo_evidence import sessions
from stockanalyzer import costs, etf_links, virtualbook
from stockanalyzer.data import schedule
from tests.test_algo_gate import CLAIM, PARITY, ROOT, SEEN, SIGNAL, _hist, _judge, _proof, _x
from tests.test_setups import DAY, _early_session

FUNDS = {"SNXX": ("SNDK", 2.0), "SNDQ": ("SNDK", -2.0), "SNDK": ("SNDK", 1.0), "SPY": ("SPY", 1.0),
         "AMDL": ("AMD", 2.0), "DAMD": ("AMD", -2.0)}
LINKS = [etf_links.EtfLink(t, u, lev, "auto" if t != u else "plain") for t, (u, lev) in FUNDS.items()]


def _order(day, ticker, at, until, trader="xfade-dbl-bottom", entry=100.0, stop=96.0, target=106.0,
           leaves=106.0, stake=1000.0):
    shares, fee = stake / entry, costs.round_trip_fee(stake / entry)
    return {"trader": trader, "id": f"{day}-{ticker}-{trader}", "ticker": ticker, "day": day,
            "in": at, "out": until, "in_ts": ac.ab._epoch(day, at), "out_ts": ac.ab._epoch(day, until),
            "entry": entry, "stop": stop, "target": target, "stake": stake, "shares": shares,
            "raw_exit": leaves, "fee_usd": fee, "managed": False, "why": "target_hit", "rank": 0}


def _frames(orders, price=101.0):
    out = {}
    for t in orders:
        index = pd.date_range(f"{t['day']} 09:30", f"{t['day']} 15:55", freq="5min", tz="America/New_York")
        bars = pd.DataFrame({"open": price, "high": price, "low": price, "close": price}, index=index)
        out[t["ticker"]] = pd.concat([out.get(t["ticker"]), bars]) if t["ticker"] in out else bars
    return {k: v[~v.index.duplicated()].sort_index() for k, v in out.items()}


# The overlaps the 30-day export showed on one bot (live-export-audit.md). December 8 traded
# before the open, which the bots and the router no longer do: moved into the session.
AUDITED = {
    "SNDK three ways": [("2026-12-02", "SNXX", "11:00", "13:55"), ("2026-12-02", "SNDK", "11:05", "13:55"),
                        ("2026-12-02", "SNDQ", "13:10", "13:55")],
    "inverse then long": [("2026-12-08", "SNDQ", "10:50", "14:30"), ("2026-12-08", "SNXX", "12:30", "14:30")],
    "two AMD funds": [("2026-12-23", "DAMD", "10:25", "15:00"), ("2026-12-23", "AMDL", "12:45", "15:00")],
}


@pytest.mark.parametrize("case", AUDITED)
@pytest.mark.parametrize("known", ["fresh account", "stored links"])
def test_the_audited_conflicts_are_refused_by_all_three(owner, monkeypatch, case, known):
    todo = [_order(*x) for x in AUDITED[case]]
    names = {t: [f"Fund {'-' if lev < 0 else ''}"] for t, (_, lev) in FUNDS.items()}
    monkeypatch.setattr(etf_links, "_NAME_LOOKUP", names.__getitem__)
    monkeypatch.setattr(etf_links, "classify", lambda t, _: next(x for x in LINKS if x.etf == t))
    if known == "stored links":
        for t, (u, lev) in FUNDS.items():
            if t != u:
                etf_links.set_link(t, u, lev, user_id=owner)
    for t in todo:
        etf_links.ensure(t["ticker"], user_id=owner)            # what tracking a ticker does
    booked = [t["id"] for t in todo if virtualbook.open_position(
        ticker=t["ticker"], trader=t["trader"], entry=t["entry"], stop=t["stop"], target=t["target"],
        user_id=owner)]
    assert booked == [todo[0]["id"]]
    assert list(ac.route(todo, LINKS, _frames(todo))["taken"]) == booked
    assert list(ac.allocated(todo, LINKS)["taken"]) == booked


def test_the_router_and_the_shared_account_give_the_same_dollars():
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00"), _order("2026-12-02", "SPY", "11:00", "12:00"),
            _order("2026-12-02", "SNDQ", "12:00", "13:00"),                 # still held inside that bar
            _order("2026-12-02", "SNDQ", "12:05", "13:00", trader="sb-mkt", leaves=96.0),
            _order("2026-12-03", "SNXX", "10:00", "11:00", target=101.0, leaves=101.0)]     # pays no fee
    todo.sort(key=lambda t: (t["in_ts"], economics.priority(t)))
    router, shared = ac.route(todo, LINKS, _frames(todo)), ac.allocated(todo, LINKS)
    assert len(router["taken"]) == 3 and router["taken"] == pytest.approx(shared["taken"])
    assert {k: ac.reason(v) for k, v in router["refused"].items()} == \
           {k: ac.reason(v) for k, v in shared["refused"].items()} == \
           {"2026-12-02-SNDQ-xfade-dbl-bottom": "holds the same stock",
            "2026-12-03-SNXX-xfade-dbl-bottom": "not worth the fee"}


def test_unsettled_money_is_refused_by_both():
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00"), _order("2026-12-02", "SPY", "13:00", "14:00"),
            _order("2026-12-03", "SPY", "11:00", "12:00")]
    router, shared = (f(cash=1100.0) for f in (
        lambda cash: ac.route(todo, LINKS, _frames(todo), cash), lambda cash: ac.allocated(todo, LINKS, cash)))
    assert list(router["taken"]) == list(shared["taken"]) == [todo[0]["id"], todo[2]["id"]]
    assert {ac.reason(v) for x in (router, shared) for v in x["refused"].values()} == {"cash"}


def _data(todo):
    rows = [{"ticker": t["ticker"], "day": t["day"], "trades": [t]} for t in todo]
    return {"change": rows, "manifest": {
        "links": {x.etf: {"link": x.__dict__} for x in LINKS}, "account": {"cash": 10_000.0},
        "strategies": {"change": ["xfade-dbl-bottom", "rev-strong-touch"]}}}


def test_the_check_names_every_order_decided_differently_and_leaves_out_forming_bar_bots(monkeypatch):
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00"), _order("2026-12-02", "SNDQ", "11:30", "12:00"),
            _order("2026-12-02", "SPY", "11:40", "12:00"),
            _order("2026-12-02", "AMDL", "11:00", "12:00", trader="rev-strong-touch")]
    result = ac.check(_data(todo), _frames(todo))
    assert (result["orders"], result["router"], result["shared"], result["differ"]) == (3, 2, 2, {})
    # Three shares risk $17.30 with costs, so a second one does not fit into $30 a day.
    assert result["limits"]["300/30"]["taken"] == 1
    assert result["limits"]["300/30"]["refused"] == {"holds the same stock": 1, "daily loss budget": 1}
    assert "no cash left" in result["never_tried"] and "holds the same stock" not in result["never_tried"]
    text = ac.render(result)
    assert "No evidence about fills" in text and "not checked by this sample: " in text
    monkeypatch.setattr(etf_links, "related_held", lambda *a: [])   # a rule both programs lost
    result = ac.check(_data(todo), _frames(todo))
    assert result["router"] == result["shared"] == 3                # they still agree with each other
    assert "by hand holds the same stock" in " ".join(result["differ"][todo[1]["id"]])
    assert f"{len(result['differ'])} orders are decided differently" in ac.render(result)


# ── every order, field by field, against an account that shares no code ─────── #

# $1,100 and one order for each answer an account can give.
BUSY = [
    (_order("2026-12-02", "SNXX", "11:00", "12:00"), ""),
    (_order("2026-12-02", "SNDQ", "11:30", "12:30"), "holds the same stock"),
    (_order("2026-12-02", "AMDL", "11:35", "12:30", target=101.0, leaves=101.0), "not worth the fee"),
    (_order("2026-12-02", "SPY", "13:00", "14:00"), "cash not settled yet"),
    (_order("2026-12-03", "SPY", "11:00", "12:00", leaves=96.0), ""),
    (_order("2026-12-04", "SNXX", "10:00", "11:00"), ""),
    (_order("2026-12-04", "SNXX", "10:10", "11:00", trader="sb-mkt"), "holds this ticker"),
    (_order("2026-12-04", "AMDL", "10:20", "11:00", entry=1500.0, stop=1450.0, target=1700.0, leaves=1700.0),
     "no whole share"),
    (_order("2026-12-04", "SPY", "10:30", "11:00"), "no cash left"),
    # 500 shares: the fee is a cent a share and the drag its two-cent floor
    (_order("2026-12-07", "SPY", "10:00", "11:00", entry=2.0, stop=1.9, target=2.3, leaves=2.3), ""),
]


def _three(todo, cash):
    router, shared = ac.route(todo, LINKS, _frames(todo), cash), ac.allocated(todo, LINKS, cash)
    return router, shared, ac.disagreements(todo, router["orders"], shared["orders"], LINKS, cash)


def test_every_answer_of_an_account_is_the_same_in_all_three():
    todo = [t for t, _ in BUSY]
    router, shared, differ = _three(todo, 1100.0)
    assert differ == {}
    for x in (router, shared):
        assert {k: r["why"] for k, r in x["orders"].items()} == {t["id"]: why for t, why in BUSY}
    assert {why or "taken" for _, why in BUSY} == set(ac.ANSWERS)
    first, last = (router["orders"][BUSY[n][0]["id"]] for n in (0, -1))
    assert (first["qty"], first["settled"], first["net"]) == (10, 1100.0, pytest.approx(10 * 6 - 5 - 1))
    assert (last["qty"], last["net"]) == (500, pytest.approx(500 * .3 - 10 - 10))


@pytest.mark.parametrize("module, name, fault", [
    (costs, "round_trip_fee", lambda qty: costs.order_fee(qty)),            # the sale is free
    (costs, "order_fee", lambda qty: 2.5),                                  # no cent a share
    (costs, "round_trip_cost", lambda entry: 0.0),                          # no drag
    (costs, "MIN_NET_TO_FEE", 0.0),                                         # any profit is enough
    (etf_links, "related_held", lambda *a: []),                             # opposite funds together
    (schedule, "settles", lambda stamp: stamp),                             # a sale buys at once
], ids=["one fee", "flat fee", "no drag", "no minimum", "no exposure rule", "no settlement"])
def test_a_fault_in_shared_code_is_found_though_both_programs_agree(monkeypatch, module, name, fault):
    """The negative control: comparing which orders were taken, as before, sees none of these."""
    monkeypatch.setattr(module, name, fault)
    router, shared, differ = _three([t for t, _ in BUSY], 1100.0)
    assert set(router["taken"]) == set(shared["taken"])
    assert "by hand" in " ".join(line for lines in differ.values() for line in lines)


def test_a_different_number_of_shares_is_a_difference():
    """$1,000 buys nine shares at 100.004 and ten at the broker's 100.00. Both are "taken"."""
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00", entry=100.004)]
    router, shared, differ = _three(todo, 10_000.0)
    assert list(router["taken"]) == list(shared["taken"])
    assert differ == {todo[0]["id"]: ["qty: router 10, shared account 9",
                                      "each is right on its own prices, the broker's are whole cents"]}


@pytest.mark.parametrize("entry, gap", [(17.035, -.29), (17.03, 0.0)])
def test_the_same_decision_in_different_dollars_is_said_and_explained(entry, gap):
    """December 9: ``xfade-early-1r`` buys 58 shares at 17.035, at the broker for 17.04. The report
    said "0 orders differ ... in cents" over totals of +0.72 and +1.01."""
    todo = [_order("2026-12-09", "SNXX", "14:50", "14:55", entry=entry, stop=16.4663, target=17.5937, leaves=17.5937)]
    result = ac.check(_data(todo), _frames(todo))
    assert result["differ"] == {} and result["router"] == result["shared"] == 1
    assert result["router_usd"] - result["shared_usd"] == pytest.approx(gap)
    assert result["gap"] == {"total": pytest.approx(gap), "rounding": pytest.approx(gap),
                             "unexplained": pytest.approx(0), "orders": int(gap != 0)}
    text = ac.render(result)
    assert ("router minus shared account -0.29 $, from 1 orders" in text) == bool(gap)
    assert ("explain -0.29 $ of it" in text and "Unexplained: +0.00 $" in text) == bool(gap)
    assert ("earn the same on every order" in text) == (not gap)


@pytest.mark.parametrize("program", [0, 1], ids=["router", "shared account"])
@pytest.mark.parametrize("field, value", [("settled", None), ("unsettled", None), ("net", None), ("net", float("nan")),
                                          ("qty", None), ("settled", ac.NOT_ASKED)])
def test_a_value_nobody_has_is_missing_evidence_not_agreement(program, field, value):
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00")]
    router, shared, differ = _three(todo, 10_000.0)
    assert differ == {}
    side, tid = (router, shared)[program]["orders"], todo[0]["id"]
    side[tid][field] = value
    lines = " ".join(ac.disagreements(todo, router["orders"], shared["orders"], LINKS)[tid])
    name = ("router", "shared account")[program]
    assert f"{name} {field}: {'missing' if value is None else value}, by hand" in lines
    del side[tid]                                                   # no record at all
    lines = " ".join(ac.disagreements(todo, router["orders"], shared["orders"], LINKS)[tid])
    assert f"{name} why: missing, by hand taken" in lines and f"{name} settled: missing" in lines


def test_cash_the_shared_account_never_looked_at_is_counted_not_guessed():
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00"),
            _order("2026-12-02", "AMDL", "11:35", "12:30", target=101.0, leaves=101.0)]
    result = ac.check(_data(todo), _frames(todo))
    assert result["differ"] == {} and result["not_asked"] == 1
    assert "cash is unknown before 1 orders" in ac.render(result)


@pytest.mark.parametrize("cash, why", [(1002.50, ""), (1002.49, "no cash left")])
def test_one_cent_decides_in_all_three(cash, why):
    todo = [_order("2026-12-02", "SNXX", "11:00", "12:00")]
    router, shared, differ = _three(todo, cash)
    assert differ == {} and router["orders"][todo[0]["id"]]["why"] == shared["orders"][todo[0]["id"]]["why"] == why


@pytest.mark.parametrize("sale, buy, why", [
    ("2026-10-09", "2026-10-12", "cash not settled yet"), ("2026-10-09", "2026-10-13", ""),    # Columbus Day
    ("2026-11-10", "2026-11-11", "cash not settled yet"), ("2026-11-10", "2026-11-12", ""),    # Veterans Day
    ("2026-11-25", "2026-11-27", ""), ("2026-12-24", "2026-12-28", "")])                       # closed days
def test_money_waits_for_the_banks_in_all_three(sale, buy, why):
    todo = [_order(sale, "SNXX", "10:00", "11:00"), _order(buy, "SPY", "11:00", "12:00")]
    router, shared, differ = _three(todo, 1100.0)
    assert differ == {} and router["orders"][todo[1]["id"]]["why"] == shared["orders"][todo[1]["id"]]["why"] == why


def test_the_account_worked_out_by_hand_knows_its_limits():
    assert ac.money_day(ac.SETTLEMENT_KNOWN[1]) == "2027-12-27"          # over a closed Friday
    for day in ("2025-07-03", "2026-09-30", "2027-12-24", "2027-12-31", "2028-01-03"):
        with pytest.raises(ValueError, match="no holidays written down"):
            ac.money_day(day)


def test_the_written_holidays_and_the_apps_calendar_agree_on_every_day_both_know():
    """Two sources, neither made from the other. A holiday missing on one side names its day."""
    for day in sessions(*ac.SETTLEMENT_KNOWN):
        theirs = pd.Timestamp(schedule.settles(ac.ab._epoch(day, "11:00")), unit="s", tz="UTC")
        assert f"{theirs.tz_convert('America/New_York'):%Y-%m-%d}" == ac.money_day(day), day


def test_orders_past_the_written_holidays_are_held_and_not_called_equal(tmp_path, capsys):
    """The end of 2027 into 2028 used to stop with an error, or pass unnoticed without a sale."""
    late = [_order("2027-12-23", "SNXX", "10:00", "11:00"), _order("2027-12-30", "SPY", "10:00", "11:00"),
            _order("2028-01-03", "SNXX", "10:00", "11:00")]
    assert ac.outside(late[:1]) == ""
    result = ac.check(_data(late), {})
    assert "2 of 3 orders are outside, first on 2027-12-30" in result["hold"] and "differ" not in result
    rows = tmp_path / "rows.json"
    data = _data(late)
    data["manifest"]["universe"] = []
    rows.write_text(json.dumps({**data, "hist": str(tmp_path)}))
    assert ac.main([str(rows)]) == 3
    text = capsys.readouterr().out
    assert "**HOLD.**" in text and "from 2026-10-01 to 2027-12-23" in text and "decided differently" not in text


# ── the file the gate asks for before it calls anything an improvement ──────── #

def _filed(tmp_path, change, base=None):
    """(file, history): what the gate has after its own replay and ``account_check.py --evidence``."""
    data, base = _data(change), base or change
    data["base"] = _data(base)["change"]
    data["manifest"]["strategies"]["base"] = data["manifest"]["strategies"]["change"]
    data["manifest"]["data"] = {}
    raw = json.dumps(data).encode()
    file = tmp_path / "account.json"
    proof.seal(file, ac.evidence(json.loads(raw), _frames([*base, *change]), raw))
    return file, {"rows": hashlib.sha256(raw).hexdigest(),
                  "ctx": {"manifest": f"manifest-{ac.ab.manifest_id(json.loads(raw)['manifest'])}"}}


def _held(file, history):
    """What the gate says about an improvement whose numbers are all in order."""
    correct, economic, notes = _judge(_hist(moved=_x()), {**CLAIM, "family": ["moved"]},
                                      account={**(x := proof.read_account(file, history)), "bots": ["moved"]})
    assert correct == [] and economic == x["problems"]
    return " ".join(economic), " ".join(notes)


def _priced(t):
    return {**t, **economics.price_trade(t, costs)}


TWO = [_order("2026-12-02", "SNXX", "11:00", "12:00"), _order("2026-12-03", "SPY", "11:00", "12:00", leaves=96.0)]


def test_a_clean_account_check_lets_an_improvement_through(tmp_path):
    file, history = _filed(tmp_path, [_priced(t) for t in TWO])
    assert proof.read_account(file, history)["bots"] == ["xfade-dbl-bottom"]
    problems, notes = _held(file, history)
    assert problems == "" and "change: 2 orders, 2 taken alike by router, shared account and" in notes
    # The account has to have seen the bot the claim is about.
    economic = _judge(_hist(moved=_x()), CLAIM, account=proof.read_account(file, history))[1]
    assert economic == ["moved: the account check saw no order of it."]
    assert "Nobody held the shared account" in _judge(_hist(moved=_x()), CLAIM, account=None)[1][0]


def test_router_and_shared_account_that_are_wrong_together_hold_an_improvement(tmp_path, monkeypatch):
    """Both forget the execution drag: the same orders, shares and dollars, and both a dollar too
    rich. Comparing them with each other shows nothing."""
    monkeypatch.setattr(costs, "round_trip_cost", lambda entry: 0.0)
    file, history = _filed(tmp_path, TWO)
    x = json.loads(file.read_text())["sides"]["change"]
    assert x["router_usd"] == pytest.approx(x["shared_usd"]) and x["taken"] == 2
    assert not any(line.startswith(("why:", "qty:")) for lines in x["differ"].values() for line in lines)
    problems, notes = _held(file, history)
    assert "change: 2 of 2 orders differ" in problems and "by hand" in problems and "taken alike" not in notes


def test_dollars_the_statistics_use_are_priced_again_by_hand(tmp_path):
    trades = [_priced(t) for t in TWO]
    trades[1]["net_usd"] += .5                                      # the account sizes its own, so it can't see this
    problems, _ = _held(*_filed(tmp_path, trades))
    assert "1 trades are not worth what an independent calculation gives, first 2026-12-03 SPY" in problems
    assert "orders differ" not in problems
    fractions = _order("2026-12-02", "SNXX", "11:00", "12:00", entry=3.0, stop=2.8, target=3.4, leaves=3.4)
    assert fractions["shares"] > 333 and ac.mispriced([{"day": "", "ticker": "", "trades": [_priced(fractions)]}]) == []


def test_a_gain_that_whole_cent_prices_turn_into_a_loss_is_held(tmp_path):
    """The broker buys 17.034 at 17.03 and 17.035 at 17.04. On 58 shares that is worth more than the gain."""
    def order(entry, leaves):
        return _order("2026-12-09", "SNXX", "14:50", "14:55", entry=entry, stop=16.4663, target=18.0, leaves=leaves)
    file, history = _filed(tmp_path, [order(17.035, 17.5948)], [order(17.034, 17.5937)])
    base, change = (json.loads(file.read_text())["sides"][k] for k in ("base", "change"))
    assert base["differ"] == change["differ"] == {} and change["shared_usd"] > base["shared_usd"]
    assert "whole-cent prices the account falls" in _held(file, history)[0]


@pytest.mark.parametrize("case, said", [
    ("no file", "unreadable"), ("edited", "edited after it was written"), ("other rows", "made from another replay"),
    ("other manifest", "made from another replay"), ("other code", "made with other code"),
    ("cut short", "unreadable (JSONDecodeError"), ("no gap", "unreadable (KeyError: 'gap'"),
    ("null for differences", "change is not what account_check.py writes"),
    ("unknown holidays", "Settlement days are written down for sales from")])
def test_an_account_check_that_does_not_fit_holds_the_claim(tmp_path, monkeypatch, case, said):
    late = [_order("2028-01-03", "SNXX", "10:00", "11:00")]
    file, history = _filed(tmp_path, late if case == "unknown holidays" else TWO)
    if case == "no file":
        file.unlink()
    elif case == "edited":
        data = json.loads(file.read_text())
        data["sides"]["change"]["router_usd"] += 100
        file.write_text(json.dumps(data))
    elif case == "cut short":
        file.write_text(file.read_text()[:-20])
    elif case in ("no gap", "null for differences"):                # sealed again, so only its content is wrong
        data = {k: v for k, v in json.loads(file.read_text()).items() if k != "id"}
        if case == "no gap":
            del data["sides"]["change"]["gap"]
        else:
            data["sides"]["change"]["differ"] = None
        proof.seal(file, data)
    elif case == "other rows":
        history["rows"] = "0" * 64
    elif case == "other manifest":
        history["ctx"]["manifest"] = "manifest-0"
    elif case == "other code":
        monkeypatch.setattr(proof.ab, "tree_fingerprint", lambda tree: "another")
    assert said in _held(file, history)[0]


def test_the_command_writes_the_file_and_refuses_changed_bars(tmp_path):
    todo = [_priced(t) for t in TWO]
    data = _data(todo)
    data["base"], m = data["change"], data["manifest"]
    m["strategies"]["base"], m["universe"], m["data"] = m["strategies"]["change"], ["SNXX", "SPY"], {}
    for ticker, bars in _frames(todo).items():
        raw = pickle.dumps({"i5": bars})
        (tmp_path / f"{ticker}.pkl").write_bytes(raw)
        m["data"][ticker] = hashlib.sha256(raw).hexdigest()
    rows, out = tmp_path / "rows.json", tmp_path / "account.json"
    rows.write_text(json.dumps({**data, "hist": str(tmp_path)}))
    assert ac.main([str(rows), "--evidence", str(out)]) == 0
    history = {"rows": hashlib.sha256(rows.read_bytes()).hexdigest(), "ctx": {"manifest": f"manifest-{ac.ab.manifest_id(m)}"}}
    assert proof.read_account(out, history)["problems"] == []
    (tmp_path / "SPY.pkl").write_bytes(b"a later download")
    with pytest.raises(ValueError, match="bars of SPY changed"):
        ac.main([str(rows), "--evidence", str(out)])


SESSIONS = sessions("2026-11-02", "2026-12-23")
XFADE = "xfade-dbl-bottom"


@pytest.fixture
def small_gate(tmp_path, monkeypatch):
    """``small_gate(spoil)``: (exit code, report) of ``algo_gate.main`` on one claimed improvement.

    Real: the rows file, ``account_check.py`` as its own process, ``read_account``, the drift
    recount, ``judge`` and the verdict. Stubbed: git, the probe, both test suites, the replay, the parity
    file and the claim's age, which have tests of their own. ``spoil(scratch, history, run)`` stands in for
    ``run_account`` and may damage what it leaves."""
    def one_a_day(gain):                                            # the gain varies, or no interval exists
        return [{**_priced(_order(d, "SNXX", "11:00", "12:00", leaves=round(100 + gain + .1 * (n % (gain + 3)), 2))),
                 "setup": "s", "family": "setups", "exit": None} for n, d in enumerate(SESSIONS)]
    sides, frames = {"base": one_a_day(2), "change": one_a_day(4)}, tmp_path / "bars"
    frames.mkdir()
    raw_bars = pickle.dumps({"i5": _frames(sides["base"])["SNXX"]})
    (frames / "SNXX.pkl").write_bytes(raw_bars)
    rows = {side: _data(todo)["change"] for side, todo in sides.items()}
    manifest = {**_data([])["manifest"], "strategies": dict.fromkeys(sides, [XFADE]), "universe": ["SNXX"],
                "data": {"SNXX": hashlib.sha256(raw_bars).hexdigest()}}
    raw = json.dumps({**rows, "linked": rows, "manifest": manifest, "hist": str(frames)}).encode()
    found = economics.evidence(*({(r["ticker"], r["day"]): r for r in rows[side]} for side in sides))
    history = {**_hist(**found), "rows": hashlib.sha256(raw).hexdigest(), "report": "# Replay A/B: **stub**\n",
               "ctx": {"mode": "etf", "expected_dates": SESSIONS, "complete_dates": SESSIONS,
                       "manifest": f"manifest-{ac.ab.manifest_id(manifest)}"}}
    leg = dict(ts=0, entry=100.0, stop=96.0, target=106.0, exit=106.0, why="target_hit", shares=10.0, net=54.0)
    parity = {**PARITY, "window": [SESSIONS[0], SESSIONS[-1]],
              "bots": {XFADE: {**SEEN, "drift": proof.drift([(d, leg, leg) for d in SESSIONS[:29]])}}}
    claim = {**CLAIM, "family": [XFADE], "because": {XFADE: "why"}, "first_session": SESSIONS[0],
             "last_session": SESSIONS[-1], "tests": {XFADE: [_proof("tests/test_account_check.py")]}}
    (tmp_path / "claim.json").write_text(json.dumps(claim))

    def git(*args, cwd=None):
        return str(ROOT) if "--show-toplevel" in args else "algolab/LEARNINGS.md" if "--name-only" in args else "0" * 40

    def replay(root, base, mode, scratch, *_):
        (scratch / gate.ROWS).write_bytes(raw)
        return history
    suite = {"failed": [], "tail": "stub", "code": 0, "verified": ["tests/test_account_check.py"]}
    for name, stub in (("git", git), ("static_scan", lambda *a: [SIGNAL]), ("run_probe", lambda *a: {}),
                       ("setup_changes", lambda *a: []), ("run_history", replay), ("run_pytest", lambda *a: suite),
                       ("trace_tests", lambda *a: {})):
        monkeypatch.setattr(gate, name, stub)
    for name, stub in (("read_parity", lambda *a: parity), ("chronology", lambda *a: ([], [])), ("not_run", lambda *a: "")):
        monkeypatch.setattr(proof, name, stub)
    report, real = tmp_path / "report.md", gate.run_account
    monkeypatch.setattr("sys.argv", ["algo_gate.py", "--base", "x", "--confirmed-algo-change", "--history", "etf", "--all-days",
                                     "--evidence", str(tmp_path / "claim.json"), "--parity", "stub", "--report", str(report)])

    def run(spoil=None):
        if spoil:
            monkeypatch.setattr(gate, "run_account", lambda root, scratch: spoil(
                scratch, history, lambda: real(root, scratch)))
        return gate.main(), report.read_text(encoding="utf-8")
    run.bars = frames / "SNXX.pkl"
    return run


def test_a_clean_account_file_goes_all_the_way_to_the_verdict(small_gate):
    code, report = small_gate()
    assert report.startswith("# Algo gate: **PASS: improvement shown on this history, ready for review**") and code == 0
    assert f"Account check, change: {len(SESSIONS)} orders, {len(SESSIONS)} taken alike" in report


@pytest.mark.parametrize("case, said", [
    ("missing", "Account check unreadable (FileNotFoundError"), ("cut short", "Account check unreadable (JSONDecodeError"),
    ("empty", "Account check unreadable (KeyError"), ("other rows", "Account check: made from another replay.")])
def test_an_account_file_that_shows_nothing_holds_the_verdict_and_never_ends_in_an_error(small_gate, case, said):
    def spoil(scratch, history, run):
        if case == "missing":
            small_gate.bars.write_bytes(b"a later download")        # so account_check.py really stops, and writes nothing
        elif case == "empty":
            (scratch / "account.json").write_text("{}")
            return scratch / "account.json"
        elif case == "other rows":
            history["rows"] = "0" * 64
        file = run()
        if case == "cut short":
            file.write_text(file.read_text(encoding="utf-8")[:-20], encoding="utf-8")
        return file
    code, report = small_gate(spoil)
    assert report.startswith("# Algo gate: **HOLD: improvement not shown**") and code == 1
    reasons = [line for line in report.splitlines() if line.startswith("> ")]
    assert said in reasons[-1] and "Direct edits" in reasons[0] and len(reasons) == 2       # and nothing else holds it


def test_the_room_to_the_neckline_reads_no_result():
    bars = _early_session()
    day = f"{pd.Timestamp(DAY):%Y-%m-%d}"
    at = bars.index[24]                                             # the bar after the confirmation
    entry = float(bars["open"].iloc[24])
    trade = {**_order(day, "SNXX", f"{at:%H:%M}", "15:00", trader="xfade-early-1r", entry=entry,
                      stop=96.9, target=entry + (entry - 96.9)), "later": False}
    rows = [{"ticker": "SNXX", "day": day, "trades": [trade]}]
    found = ac.room(rows, {"SNXX": bars}, "xfade-early-1r")
    assert found["entries"] == 1 and found["neckline nearer than the target"] == (98.25 < trade["target"])
    trade.update(raw_exit=1.0, why="stop", net_usd=-999.0)
    assert ac.room(rows, {"SNXX": bars}, "xfade-early-1r") == found
    json.dumps(found)
