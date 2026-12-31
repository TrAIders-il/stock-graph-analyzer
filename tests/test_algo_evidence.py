"""What a claimed improvement needs besides its numbers (``scripts/algo_evidence.py``), and
negative controls: inputs that look like an improvement and must not pass as one."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from scripts import algo_economics as economics, algo_evidence as proof, algo_gate as gate
from tests.test_algo_gate import ACCOUNT, CLAIM, FIX, PARITY, SEEN, _hist, _judge, _proof, _x

ET = "America/New_York"
BOT, COPY = "xfade-dbl-bottom", "xfade-score"


# ── parity: seen to trade like the worker, by this code, on these bars ──────── #

DAYS = proof.sessions("2026-11-02", "2026-12-31")
FUNDS = {"SNXX": "SNDK", "SNDQ": "SNDK"}
SESSIONS = [[t, d, 390, []] for t in FUNDS for d in DAYS]          # every minute of each was there


def _side(day, clock="10:05:00", **changes):
    x = {**dict(ts=pd.Timestamp(f"{day} {clock}", tz=ET).timestamp(), entry=100.0, stop=98.0, target=104.0,
                exit=104.0, why="target_hit", shares=10.0), **changes}
    return {"net": x["shares"] * (x["exit"] - x["entry"] - .1) - 5, **x}


def _line(day, trader=BOT, ticker="SNXX", clock="10:05:01", **live):
    return {"trader": trader, "ticker": ticker, "day": day, "live": _side(day, clock, **live), "replay": _side(day)}


@pytest.fixture
def evidence(tmp_path):
    """``evidence(lines, **changes)``: the file a run would write, read back against its tree."""
    tree, bars = tmp_path / "tree", tmp_path / "bars"
    (tree / "stockanalyzer").mkdir(parents=True)
    (tree / "stockanalyzer" / "bot.py").write_text("RULE = 1\n")
    bars.mkdir()
    (bars / "SNXX.pkl").write_bytes(b"bars")
    file = tmp_path / "parity.json"

    def make(lines, **changes):
        proof.write_parity(file, **{**dict(
            code=proof.code_id(tree), data=proof.data_id(bars), hist=str(bars), window=[DAYS[0], DAYS[-1]],
            tickers=FUNDS, settings={"path": "minutes", "cache": "live"}, lines=lines,
            sessions=SESSIONS), **changes})
        return proof.read_parity(file, tree)
    make.tree, make.bars, make.file = tree, bars, file
    return make


GOOD = [_line(d) for d in DAYS[:proof.MIN_SIGNALS]]


def test_enough_distinct_matches_and_no_mismatch_are_needed(evidence):
    """29 is how much must have been seen. Signals of one day move together, so it is no
    confidence level, and too few of them hold a claim without a word against the bot."""
    assert proof.MIN_SIGNALS == 29
    assert proof.unproven(BOT, evidence(GOOD)) == ""
    few = proof.unproven(BOT, evidence(GOOD[:-1]))
    assert few.startswith("inconclusive") and "agree on 28 distinct signals" in few and "on 28 dates" in few
    assert "not as a confidence level" in few and "%" not in few
    assert "agree on 5 distinct" in proof.unproven(BOT, evidence(GOOD[:5]))
    # Two stocks on each of 14 days: 28 signals, but only 14 dates.
    two = evidence([_line(d, ticker=t) for d in DAYS[:14] for t in FUNDS], tickers={"SNXX": "SNDK", "SNDQ": "MU"})
    assert "agree on 28 distinct signals of xfade-dbl-bottom, on 14 dates" in proof.unproven(BOT, two)
    for lost in ("live", "replay"):                      # an unmatched trade is an observation too
        report = evidence([*GOOD, {**_line(DAYS[-1]), lost: None}])
        assert "part on 1 trades" in proof.unproven(BOT, report)


def test_copies_and_twin_funds_add_no_independent_match(evidence):
    copied = [_line(d, COPY) for d in DAYS[:29]]
    assert f"agree on 0 distinct signals of {BOT}" in proof.unproven(COPY, evidence(copied))
    mixed = evidence([*GOOD[:15], *copied[15:]])
    assert "agree on 15" in proof.unproven(BOT, mixed) and "agree on 15" in proof.unproven(COPY, mixed)
    assert proof.unproven(COPY, evidence([*GOOD, *copied])) == ""
    twins = evidence([_line(d, ticker=t) for d in DAYS[:15] for t in FUNDS])
    assert twins["bots"][BOT]["matched"] == 30 and "agree on 15" in proof.unproven(BOT, twins)


@pytest.mark.parametrize("live, said", [
    (dict(clock="10:10:01"), "+1 bars apart"),            # 301 s late: "the same" until now
    (dict(clock="10:09:59"), ""),                         # late inside the very same bar
    (dict(entry=100.24), "entry +0.12 R apart"),          # 0.24% of the price: "the same" until now
    (dict(entry=100.20), ""), (dict(stop=97.5), "stop -0.25 R apart"),
    (dict(shares=20.0), "$2000 against $1000"),           # a scored bot at its double stake
    (dict(why="eod"), "left for eod and target_hit")])
def test_a_match_is_measured_by_bar_and_planned_risk(evidence, live, said):
    why = proof.unproven(BOT, evidence([_line(DAYS[0], **live), *GOOD[1:]]))
    assert (said in why and "part on 1 trades" in why) if said else why == ""


def test_two_trades_without_shares_are_no_match(evidence):
    """They used to be "equal", and the drift then divided by no shares at all."""
    line = _line(DAYS[0], shares=0.0)
    line["replay"].update(shares=0.0, net=-5.0)
    why = proof.unproven(BOT, evidence([line, *GOOD[1:]]))
    assert "part on 1 trades" in why and "no money in the replay's trade" in why


def test_a_stop_filled_far_from_the_replays_price_is_uncertain_not_equal(evidence):
    line = _line(DAYS[0], why="stop_hit", exit=92.0)
    line["replay"].update(why="stop_hit", exit=98.0)
    why = proof.unproven(BOT, evidence([line, *GOOD[1:]]))
    assert why.startswith("uncertain. 1 exits") and "-3.00 R" in why


def test_one_missing_minute_holds_the_evidence_and_is_named(evidence):
    """A session used to count as soon as one of its 390 minutes was there. In the others the
    worker walks an assumed path, so a stop gap in them would never show."""
    assert proof.unproven(BOT, evidence(GOOD)) == ""                     # every minute: the positive control
    first, rest = SESSIONS[0][:2], SESSIONS[1:]
    sparse = [f"{h}:{m:02d}" for h in range(10, 16) for m in range(60)]
    for gone, said in ((["10:07"], "lacks 1 of 390 (10:07)"), (sparse, "lacks 360 of 390 (10:00, 10:01, 10:02 ...)")):
        why = proof.unproven(BOT, evidence(GOOD, sessions=[[*first, 390, gone], *rest]))
        assert why.startswith("inconclusive") and f"{' '.join(first)} {said}" in why
    # Also where nothing traded: the file can't show that the gap hid no trade of the worker.
    assert (SESSIONS[-1][0], SESSIONS[-1][1]) not in {(x["ticker"], x["day"]) for x in GOOD}
    assert "1 of" in proof.unproven(BOT, evidence(GOOD, sessions=[*SESSIONS[:-1], [*SESSIONS[-1][:3], ["10:07"]]]))
    # The old file said "partial" in one word. It can't be read as complete.
    assert "unreadable" in proof.unproven(BOT, evidence(GOOD, sessions=[[*first, "partial"], *rest]))


@pytest.mark.parametrize("changes, said", [
    (dict(sessions=SESSIONS[1:]), "sessions missing"), (dict(sessions=[*SESSIONS, SESSIONS[0]]), "twice"),
    (dict(sessions=[*SESSIONS, ["SNXX", "2027-01-04", 390, []]]), "outside its window"),
    (dict(sessions=[[*SESSIONS[0][:2], 0, []], *SESSIONS[1:]]), "miss minute bars"),
    (dict(lines=[*GOOD, GOOD[0]]), "the same trade twice"), (dict(data={}), "none recorded"),
    (dict(settings={"path": "assumed", "cache": "live"}), "real minute bars"), (dict(version=0), "unreadable")])
def test_an_incomplete_run_does_not_count(evidence, changes, said):
    lines = changes.pop("lines", GOOD) if "lines" in changes else GOOD
    why = proof.unproven(BOT, evidence(lines, **changes))
    assert "does not count" in why and said in why


def test_parity_must_be_for_exactly_the_claims_sessions(evidence):
    """Worker and replay parted on the first day. A file started one day later doesn't say so, has 29
    good signals and every session of its own window, and used to pass."""
    funds = {t: t for t in economics.MODES["etf"]}
    pinned = {"because": {BOT: "why"}, "tests": {BOT: [_proof()]}}
    claim = {**CLAIM, **pinned, "family": [BOT], "first_session": DAYS[0], "last_session": DAYS[-1]}
    history = _hist(**{BOT: _x()})
    history["ctx"].update(expected_dates=DAYS, complete_dates=DAYS)

    def parity(days, lines):
        return evidence(lines, tickers=funds, window=[days[0], days[-1]],
                        sessions=[[t, d, 390, []] for t in funds for d in days])

    def judged(file, what=claim):
        return _judge(history, what, parity=file, account={**ACCOUNT, "bots": [BOT]})[:2]
    good = [_line(d) for d in DAYS[1:30]]
    assert judged(parity(DAYS, good)) == ([], [])                        # the claim's own window: the positive control
    bad = [_line(DAYS[0], why="eod"), *good]
    assert "part on 1 trades" in judged(parity(DAYS, bad))[1][0]
    for days in (DAYS[1:], DAYS[:-1], proof.sessions("2026-10-30", DAYS[-1])):       # late, short, and early too
        file = parity(days, good)
        assert file["window"] == [days[0], days[-1]] and proof.unproven(BOT, file, "etf") == ""
        correct, economic = judged(file)
        assert correct == [] and len(economic) == 1
        assert f"is for {days[0]} to {days[-1]}, the claim for {DAYS[0]} to {DAYS[-1]}" in economic[0]
        assert judged(file, {**FIX, **pinned}) == ([], [])               # a correction needs no parity
    assert "no window" in judged({**file, "window": None})[1][0]


def test_parity_belongs_to_its_code_and_bars(evidence):
    def why():
        return proof.unproven(BOT, proof.read_parity(evidence.file, evidence.tree))
    evidence(GOOD)
    assert why() == ""
    (evidence.tree / "stockanalyzer" / "bot.py").write_text("RULE = 2\n")
    assert "made with other code" in why()
    evidence(GOOD, code={**proof.code_id(evidence.tree), "packages": {"pandas": "1.0"}})
    assert "made with other code" in why()
    evidence(GOOD)
    (evidence.bars / "SNXX.pkl").write_bytes(b"a later download")
    assert "bars are gone or changed: SNXX.pkl" in why()
    evidence(GOOD[:3])
    data = json.loads(evidence.file.read_text())
    data["lines"] = GOOD
    evidence.file.write_text(json.dumps(data))
    assert "edited after it was written" in why()
    evidence.file.unlink()
    assert "unreadable" in why()


def test_a_bar_with_two_values_that_a_decision_may_have_read_holds_the_evidence(evidence):
    """The archive keeps the first value and says so. Nobody knows which one is true."""
    def why(t, frame="i5", symbol="SNXX"):
        clash = {"symbol": symbol, "frame": frame, "t": t, "kept": [1.0], "offered": [2.0]}
        (evidence.bars / proof.CONFLICTS).write_text(json.dumps([clash]))
        return proof.unproven(BOT, evidence(GOOD))
    assert "1 days of a chart, 0 of them before its window, first 2026-11-10 SNXX i1" in why("2026-11-10T10:07:00-05:00", "i1")
    # The session before the window is in the charts of its first morning. This used to pass.
    assert "1 of them before its window, first 2026-10-30 SNXX i5" in why("2026-10-30T10:05:00-04:00")
    # So is a daily bar of the spring, or the underlying's weekly bar of 2023.
    assert "first 2026-04-08 SNXX daily 1Y" in why("2026-04-08T00:00:00", "daily 1Y")
    assert "first 2023-05-01 SNDK daily 5Y" in why("2023-05-01T00:00:00", "daily 5Y", "SNDK")
    assert "first 2026-12-31" in why("2026-12-31T15:55:00-05:00")            # the last session counts
    assert why("2027-01-04T10:05:00-05:00") == ""                            # nothing judged was open any more
    assert "unreadable" in why("soon")
    (evidence.bars / proof.CONFLICTS).write_text("[]")    # struck out afterwards
    assert "gone or changed: conflicts.json" in proof.unproven(BOT, proof.read_parity(evidence.file, evidence.tree))


# ── drift: "the same trade" is not the same money ────────────────────────────── #

def test_the_evidence_says_how_many_dollars_matched_trades_differ_by(evidence):
    """December 4: six matches of six, and not one of them earned the same."""
    def side(entry, shares, net, ts):
        return dict(ts=ts, entry=entry, stop=21.1788, target=22.9812, exit=22.9812, why="target_hit", shares=shares, net=net)
    line = {"trader": BOT, "ticker": "SNXX", "day": "2026-12-04",
            "live": side(21.996, 45.4628, 38.78995, 1796409001.0), "replay": side(22.0, 45.4545, 38.59996, 1796409000.0)}
    read = evidence([line])["bots"][BOT]
    x = read["drift"]
    assert read["matched"] == x["pairs"] == 1 and x["net_usd"] == pytest.approx(.19, abs=.001)
    assert x["mean_r"] == pytest.approx(.19 / 37.33, abs=.0001)
    assert json.loads(evidence.file.read_text())["drift"][BOT] == x

    def told(lines):
        x = evidence(lines)["bots"][BOT]["drift"]
        return x, {kind: round(proof.charge([k]), 4) for kind, k in x["exits"].items()}
    assert told([line])[1] == {"target": .22} and proof.permitted() == pytest.approx(.22)       # one day settles nothing
    # Twenty-nine days on which the worker always earned a little less. Twenty-eight are too few.
    x, cost = told([_line(d, entry=100.1) for d in DAYS[:29]])
    assert (x["pairs"], x["days"], cost) == (29, 29, {"target": .05}) and x["mean_r"] == pytest.approx(-.05)
    assert told([_line(d, entry=100.1) for d in DAYS[:28]])[1] == {"target": .22}
    # Give and take cancels in the mean but not in what is charged for it.
    x, cost = told([_line(d, entry=100 + .1 * (-1) ** n) for n, d in enumerate(DAYS[:30])])
    assert abs(x["mean_r"]) < 1e-9 and cost == {"target": .05}
    # Trades of one day are one observation, however many there are.
    x, cost = told([_line(DAYS[n], ticker=t, entry=100.1) for n in range(20) for t in FUNDS])
    assert (x["pairs"], x["days"], cost) == (40, 20, {"target": .22})


def test_what_is_charged_is_the_widest_gap_of_that_exit():
    often, rare = dict(days=29, worst_r=-.08), dict(days=28, worst_r=-.08)
    assert proof.charge([often]) == .08 and proof.charge([rare]) == proof.charge([None]) == proof.permitted()
    assert proof.charge([{**rare, "worst_r": -.3}]) == .3                    # the floor hides nothing wider
    assert proof.charge([None], 3.0) == proof.permitted(3.0) > proof.permitted()
    # A copy is charged for its base too, whichever of the two is worse or less known.
    assert proof.charge([often, {**often, "worst_r": .15}]) == .15 and proof.charge([often, None]) == proof.permitted()


# ── time order: the rule before the sessions it is judged on ─────────────────── #

RULE = {**{k: CLAIM[k] for k in ("claim", "family", "universe", "effect_usd")}, "registered": "2020-01-01",
        "first_session": "2027-01-04", "last_session": "2027-03-31"}
BEFORE, AFTER = "2026-12-30T12:00:00-05:00", "2027-01-04T10:00:00-05:00"
# A small app: the worker runs one setup, its report thread and the replay script share the replay.
TREE = {
    "stockanalyzer/radar_worker.py": "def main():\n    from .setups import fade\n"
                                     "    from stockanalyzer.dailyreport import report_thread\n",
    "stockanalyzer/setups/__init__.py": "", "stockanalyzer/setups/fade.py": "RULE = 1\n",
    "stockanalyzer/dailyreport.py": "from stockanalyzer import replay\n", "stockanalyzer/replay.py": "FILLS = 1\n",
    "stockanalyzer/ui/screen.py": "TITLE = 1\n", "scripts/algo_replay_ab.py": "from stockanalyzer import replay\n",
    "app.py": "PAGE = 1\n", "requirements.txt": "pandas>=2\n"}


def _write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """``repo(when, **files)`` commits the files at that time and publishes the branch."""
    def git(*args):
        return gate.git("-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=tmp_path)
    git("init", "-q")

    def commit(when, publish=True, files=None, **claim):
        _write(tmp_path, {**TREE, **(files or {})})
        (tmp_path / "claim.json").write_text(json.dumps({**RULE, **claim}))
        for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
            monkeypatch.setenv(name, when)
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "x")
        sha = git("rev-parse", "HEAD")
        if publish:
            git("update-ref", "refs/remotes/origin/x", sha)
        return sha
    commit.root = tmp_path
    return commit


def _order(repo, **claim):
    problems, notes = proof.chronology(repo.root / "claim.json", {**RULE, **claim}, repo.root)
    return " ".join(problems), " ".join(notes)


def test_a_rule_committed_and_published_before_its_first_session_is_in_order(repo):
    sha = repo(BEFORE)
    problems, notes = _order(repo)
    assert problems == "" and sha[:8] in notes and "push time on GitHub" in notes
    # The reasons and tests may follow later. The rule keeps its first date.
    repo(AFTER, because={"moved": "explained later"})
    assert _order(repo) == (problems, notes)


@pytest.mark.parametrize("case, said", [
    ("late", "after its first judged session 2027-01-04 opened"), ("backdated", "after its first judged session"),
    ("only here", "on no remote branch"), ("edited", "differs from the committed one"),
    ("retuned", "after its first judged session"), ("app changed", "changed after the rule was frozen"),
    ("file added", "stockanalyzer/new.py"), ("no commit", "not committed"), ("no sessions", "names no first_session")])
def test_a_date_in_the_file_alone_proves_no_order(repo, case, said):
    """Every one of these carries ``registered: 2020-01-01``, which was all the gate asked for."""
    claim = {}
    if case == "backdated":                              # its own date is fine, its parent's is not
        repo(AFTER, effect_usd=9.0)
    if case != "no commit":
        repo(AFTER if case == "late" else BEFORE, publish=case != "only here")
    if case == "edited":
        claim = {"effect_usd": .5}
    elif case == "retuned":
        repo(AFTER, effect_usd=.5)
        claim = {"effect_usd": .5}
    elif case == "app changed":
        repo(AFTER, files={"stockanalyzer/setups/fade.py": "RULE = 2\n"})
    elif case == "file added":                           # and not committed
        _write(repo.root, {"stockanalyzer/new.py": "", "stockanalyzer/radar_worker.py": "from . import new\n"})
    elif case == "no sessions":
        claim = {"first_session": None}
    assert said in _order(repo, **claim)[0]


@pytest.mark.parametrize("path, text, said", [
    ("stockanalyzer/setups/fade.py", "RULE = 2\n", "That is another rule"),
    ("stockanalyzer/setups/fade.py", "# why\nRULE = 1\n", ""),              # the same program
    ("stockanalyzer/ui/screen.py", "TITLE = 2\n", ""),                      # used to hold a valid claim
    ("stockanalyzer/dailyreport.py", "from stockanalyzer import replay\nX = 1\n", ""),
    ("scripts/algo_replay_ab.py", "COSTS = 0\n", "The measuring code changed"),       # used to pass unseen
    ("stockanalyzer/replay.py", "FILLS = 2\n", "The measuring code changed"),
    ("app.py", "PAGE = 2\n", "can't be told"), ("requirements.txt", "pandas>=3\n", "can't be told"),   # so did these
    ("stockanalyzer/list.csv", "SNXX\n", "can't be told"), ("notes.md", "x\n", "")])
def test_a_change_after_the_freeze_is_judged_by_what_runs_it(repo, path, text, said):
    repo(BEFORE)
    _write(repo.root, {path: text})
    problems, _ = proof.chronology(repo.root / "claim.json", RULE, repo.root)
    assert len(problems) == bool(said) and said in " ".join(problems) and (not said or path in problems[0])


def test_a_repaired_tool_keeps_the_sessions_once_it_is_named_and_a_rule_never_does(repo):
    repo(BEFORE)
    _write(repo.root, {"scripts/algo_replay_ab.py": "COSTS = 0\n"})
    assert "rerun replay and parity" in _order(repo)[0]
    named = {"scripts/algo_replay_ab.py": "the fee was charged twice"}
    problems, notes = _order(repo, remeasured=named)
    assert problems == "" and "the fee was charged twice" in notes
    assert "The measuring code changed" in _order(repo, remeasured={"scripts/algo_replay_ab.py": " "})[0]
    _write(repo.root, {"stockanalyzer/setups/fade.py": "RULE = 2\n"})
    assert "another rule" in _order(repo, remeasured={**named, "stockanalyzer/setups/fade.py": "a repair"})[0]
    (repo.root / proof.WORKER).unlink()                   # then nobody knows what the bots run
    assert "can't be told" in _order(repo, remeasured=named)[0]


def test_the_real_worker_reaches_the_rules_and_not_the_replay():
    rule = proof._reach(proof.ROOT, [proof.WORKER], proof.ASIDE)
    tool = proof._reach(proof.ROOT, proof.JUDGES)

    def app(*names):
        return {f"stockanalyzer/{n}.py" for n in names}
    assert app("setups/double_bottom", "setups/base", "setup_bots", "scored_bots", "virtualbook", "manage", "costs",
               "etf_links", "pipeline", "analysis/asof", "data/schedule", "data/providers", "db/repositories/trades") <= rule
    judging = app("replay", "replay_scan", "setups/harness", "db/sandbox")
    assert judging <= tool and not judging & rule
    assert {"scripts/algo_economics.py", "scripts/algo_evidence.py", *proof.JUDGES} <= tool
    assert not [p for p in rule if p.startswith(("stockanalyzer/ui/", "stockanalyzer/charting/"))]
    assert all((proof.ROOT / p).is_file() for p in (proof.WORKER, *proof.ASIDE, *proof.JUDGES, *proof.OPEN))


def test_new_sessions_add_up_but_known_ones_never_count():
    due = proof.sessions(RULE["first_session"], RULE["last_session"])
    known = proof.sessions("2026-12-01", "2026-12-31")

    def said(ran, whole=None):
        problems, notes = proof.window(RULE, {"economics": {}, "ctx": {"expected_dates": ran, "complete_dates": ran if whole is None else whole}})
        return " ".join(problems), " ".join(notes)
    assert said(due) == ("", "")
    for n in (1, 20, 21):
        assert said(due[:n])[0] == f"Collecting: {n} of {len(due)} sessions. One verdict, after {due[-1]}."
    assert f"{len(known)} sessions before 2027-01-04 were known" in said(known + due)[0]
    assert "were known" in said(known)[0]
    assert f"1 judged sessions are missing, first {due[3]}" in said(due[:3] + due[4:])[0]
    assert "after the declared last one" in said(due + ["2027-04-01"])[0]
    assert "doesn't say which sessions" in said([])[0]
    # A session without bars is reported. It is not held against the setup.
    assert said(due, due[2:]) == ("", f"Uncertain: 2 of {len(due)} sessions lack usable bars for at least one ticker.")


def test_the_replay_is_kept_to_the_claims_own_sessions():
    assert gate.judged_days(RULE, "2027-01-20") == ["--from", "2027-01-04", "--to", "2027-01-19"]
    assert gate.judged_days(RULE, "2027-06-01")[-1] == "2027-03-31"
    assert gate.judged_days(RULE, "2027-01-04") == [] == gate.judged_days({**RULE, "claim": "correction"}, "2027-06-01")


def test_nobody_checked_the_order_means_hold_but_a_correction_does_not_need_it():
    history = _hist(moved=dict(trades=40, changed=40, uncosted=0, delta_usd=80.0, delta_mean=2.0, delta_p=.001,
                               delta_no_best=60.0, edge="positive", change="positive"))
    assert _judge(history, CLAIM)[1] == []
    assert "before its data" in _judge(history, CLAIM, timing=None)[1][0]
    fix = {k: CLAIM[k] for k in ("because", "tests")} | {"claim": "correction"}
    assert _judge(history, fix, timing=None, parity=None)[:2] == ([], [])


# ── negative controls: from trades to the verdict ────────────────────────────── #

JUDGED = proof.sessions("2026-10-01", "2026-12-31")
SPAN = {**CLAIM, "first_session": JUDGED[0], "last_session": JUDGED[-1]}


def _trades(gain, seed, entry=100.0, days=JUDGED, **changes):
    """One trade a day that leaves about ``gain`` dollars a share above 100."""
    noise = np.random.default_rng(seed).normal(0, .3, len(JUDGED))
    out = {}
    for d, x in zip(JUDGED, noise):
        t = dict(trader="moved", setup="s", family="setups", entry=entry, stop=95.0, target=110.0, shares=10.0,
                 raw_exit=100 + gain + float(x), exit=None, why="eod", **{"in": "10:05", "out": "11:00"}) | changes
        out["SNXX", d] = {"trades": [{**t, **economics.price_trade(t, economics._model())}] if d in days else []}
    return out


def _bars(opened=100.0, low=99.0):
    index = pd.DatetimeIndex([pd.Timestamp(f"{d} {c}", tz=ET) for d in JUDGED for c in ("10:05", "11:00")])
    return {"SNXX": pd.DataFrame({"open": opened, "low": low}, index=index)}


def _history(base, change, bars=None, ran=JUDGED):
    worst = [economics.cautious(x, bars or _bars()) for x in (base, change)]
    data = economics.evidence(base, change)
    return {**_hist(), "economics": data, "cautious": economics.evidence(worst[0][0], worst[1][0]),
            "doubts": worst[1][1], "changed_bots": [b for b, x in data.items() if x["changed"]],
            "ctx": {"mode": "etf", "expected_dates": ran, "complete_dates": ran}}


def _numbers_pass(history):
    return economics.promotion(history["economics"], ["moved"], 1.0)["moved"] == ""


def test_the_positive_control_passes_so_the_others_mean_something():
    history = _history(_trades(1.5, 1), _trades(2.5, 2))
    assert _numbers_pass(history) and _judge(history, SPAN)[:2] == ([], [])


def test_a_known_deterioration_never_passes_as_an_improvement():
    correct, economic, _ = _judge(_history(_trades(2.5, 2), _trades(1.5, 1)), SPAN)
    assert correct == [] and any("worse than before by" in x for x in economic)


def test_an_unchanged_bot_is_no_improvement():
    same = _trades(2.5, 1)
    history = _history(same, same, _bars(low=90.0))
    correct, economic, notes = _judge(history, SPAN)
    assert correct == [] and economic == ["moved: inconclusive, 0 of 30 changed dates."]
    assert any("Nothing moved" in n for n in notes)


def test_deleting_the_losing_dates_is_seen():
    base, change = _trades(1.5, 1), _trades(2.5, 2)
    lost = JUDGED[::3]
    for d in lost:
        change["SNXX", d] = _trades(-4.0, 3)["SNXX", d]
    assert not _numbers_pass(_history(base, change))
    a, b = ({k: v for k, v in rows.items() if k[1] not in lost} for rows in (base, change))
    kept = [d for d in JUDGED if d not in lost]
    assert _numbers_pass(_history(a, b))                          # the numbers alone are fooled
    assert any("Dates were dropped" in x for x in _judge(_history(a, b), SPAN)[1])
    hidden = _judge(_history(a, b, ran=kept), SPAN)[1]            # and when the calendar is cut as well
    assert any("judged sessions are missing" in x for x in hidden)


def test_a_gain_from_fills_nobody_saw_is_uncertain():
    """The bar opened at 101 and traded down to 100. The base bought the open; the change is
    booked at 100, a price that was printed but that no look of the worker is known to have met."""
    history = _history(_trades(2.5, 1, entry=101.0), _trades(2.5, 2, entry=100.0), _bars(opened=101.0))
    assert _numbers_pass(history)
    correct, economic, notes = _judge(history, SPAN)
    assert correct == [] and len(economic) == 1 and "moved: uncertain. The gain needs fills" in economic[0]
    assert any(f"moved, uncertain: {len(JUDGED)} purchases below the bar's open" in n for n in notes)


def test_a_stop_is_counted_at_the_low_of_its_bar_and_a_loser_is_kept():
    stopped = _trades(-5.0, 1, why="stop", raw_exit=95.0)
    rows, doubts = economics.cautious(stopped, _bars(low=93.0))
    assert doubts["moved"] == {"fills": 0, "stops": len(JUDGED), "missing": 0, "usd": pytest.approx(-20.0 * len(JUDGED))}
    assert all(r["trades"][0]["raw_exit"] == 93.0 for r in rows.values())
    inside, doubts = economics.cautious(stopped, _bars(opened=101.0, low=95.0))
    assert inside == stopped and doubts["moved"]["fills"] == len(JUDGED)      # losses never vanish
    blind, doubts = economics.cautious(stopped, {})
    assert doubts["moved"]["missing"] == len(JUDGED)
    assert economics.evidence(blind, blind)["moved"]["uncosted"] == 2 * len(JUDGED)


def _parity(live_entry, why="eod"):
    """29 matched trades of the judged bot, bought by the worker at ``live_entry`` instead of 100."""
    def side(entry):
        return dict(ts=0, entry=entry, stop=95.0, target=110.0, exit=102.0, why=why, shares=10.0,
                    net=10 * (102.0 - entry - .1) - 5)
    live, replayed = side(live_entry), side(100.0)
    assert proof.agree(live, replayed)                    # permitted: parity calls it the same trade
    return {**PARITY, "window": [JUDGED[0], JUDGED[-1]],
            "bots": {"moved": {**SEEN, "drift": proof.drift([(d, live, replayed) for d in DAYS[:29]])}}}


def _with_drift(base, change, parity, bars=None):
    drifted = economics.evidence(*proof.with_drift(base, change, parity))
    return _judge(_history(base, change, bars), SPAN, parity=parity, drifted=drifted)


def test_a_tiny_gain_inside_the_permitted_drift_is_uncertain_and_a_large_one_is_not():
    """Four dollars a session, highly significant. The worker buys 0.05 R worse than the replay on
    every trade, which parity permits and used to leave out of the verdict."""
    base, tiny, large = _trades(1.5, 1), _trades(1.9, 2), _trades(2.5, 2)
    assert _numbers_pass(_history(base, tiny))
    exact, worse = _parity(100.0), _parity(100.25)
    assert _with_drift(base, tiny, exact)[:2] == ([], [])               # the same gain, nothing to erase it
    correct, economic, notes = _with_drift(base, tiny, worse)
    assert correct == [] and len(economic) == 1
    assert "moved: uncertain. What worker and replay were seen to differ by could overturn" in economic[0]
    assert any("29 matched trades on 29 days" in n and "0.050 R" in n for n in notes)
    assert _with_drift(base, large, worse)[:2] == ([], [])              # a real gain isn't rejected
    unasked = _judge(_history(base, large), SPAN, parity=worse, drifted=None)[1]
    assert unasked == ["Nobody asked whether the dollars between worker and replay could make up the gain."]


def test_an_exit_nobody_compared_is_charged_all_that_is_permitted():
    base, large = _trades(1.5, 1), _trades(2.5, 2)
    economic = _with_drift(base, large, _parity(100.0, why="target_hit"))[1]     # these trades leave at the close
    assert len(economic) == 1 and "uncertain. What worker and replay" in economic[0]


def test_one_slipped_stop_is_not_averaged_away_by_many_exact_targets():
    """29 targets without a cent of difference and one stop that cost the worker 0.2 R. In one average
    over 30 days that was 0.02 R, also for a claim whose every trade leaves at a (trailed) stop."""
    def side(entry, leaves, why):
        return dict(ts=0, entry=entry, stop=95.0, target=110.0, exit=leaves, why=why, shares=10.0,
                    net=10 * (leaves - entry - .1) - 5)
    exact, slipped, booked = side(100.0, 110.0, "target_hit"), side(100.5, 94.5, "stop_hit"), side(100.0, 95.0, "stop_hit")
    assert proof.agree(slipped, booked)
    seen = proof.drift([*((d, exact, exact) for d in DAYS[:29]), (DAYS[29], slipped, booked)])
    assert seen["exits"]["stop"]["worst_r"] == pytest.approx(-.2) and seen["mean_r"] == pytest.approx(-.2 / 30)
    parity = {**PARITY, "window": [JUDGED[0], JUDGED[-1]], "bots": {"moved": {**SEEN, "drift": seen}}}
    # A bar low above every exit: what a stop loses inside its bar is another control's subject.
    calm = _bars(low=999.0)

    def verdict(gain, why):
        return _with_drift(_trades(1.5, 1, why=why), _trades(gain, 2, why=why), parity, calm)
    assert verdict(1.9, "target")[:2] == ([], [])                       # the same four dollars, left at the target
    correct, economic, notes = verdict(1.9, "stop")
    assert correct == [] and len(economic) == 1 and "uncertain. What worker and replay" in economic[0]
    assert any("stop 0.220 R (1 on 1 days, furthest -0.200 R), target 0.000 R (29 on 29 days" in n for n in notes)
    assert verdict(4.5, "stop")[:2] == ([], [])                         # a gain larger than that still counts


def test_a_trade_both_sides_made_strays_alike_and_leaves_no_difference():
    same = _trades(2.5, 1)
    base, change = proof.with_drift(same, same, _parity(100.25))
    x = economics.evidence(base, change)["moved"]
    assert x["changed"] == 0 and x["net_usd"] == pytest.approx(
        economics.evidence(same, same)["moved"]["net_usd"] - .05 * 50 * len(JUDGED))


def test_a_skipped_test_proves_nothing():
    history = _history(_trades(1.5, 1), _trades(2.5, 2))
    correct = _judge(history, SPAN, verified=set())[0]
    assert len(correct) == 1 and "no complete passing run" in correct[0]
