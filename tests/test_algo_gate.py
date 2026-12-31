"""The algorithm-regression gate's own logic (scripts/algo_gate.py, algo_probe.py).

The end-to-end run needs two source trees and ~2 minutes, so it is exercised by
running the gate itself; these pin the pure pieces it decides with.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import algo_evidence as proof
from scripts import algo_gate as gate
from scripts import algo_probe as probe

ROOT = Path(__file__).resolve().parents[1]


def test_paths_are_classified_by_their_role_in_a_decision():
    assert gate._area("stockanalyzer/explain/swing.py") == "core"
    assert gate._area("stockanalyzer/analysis/orb.py") == "core"
    assert gate._area("stockanalyzer/setups/orb.py") == "core"          # every setup,
    assert gate._area("stockanalyzer/setups/double_bottom.py") == "core"  # traded or not
    assert gate._area("stockanalyzer/setups/base.py") == "core"
    assert gate._area("stockanalyzer/setups/harness.py") == "simulator"
    assert gate._area("stockanalyzer/pipeline.py") == "inputs"
    assert gate._area("stockanalyzer/data/providers.py") == "inputs"
    assert gate._area("app.py") == "execution"
    assert gate._area("stockanalyzer/radar_worker.py") == "execution"
    assert gate._area("stockanalyzer/replay.py") == "simulator"
    assert gate._area("docs/local-setup.md") is None
    assert gate._area("stockanalyzer/ui/history.py") is None


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """A throwaway git repo with one core file committed; returns (root, base sha)."""
    def run(*args):
        return gate.git("-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=tmp_path)
    run("init", "-q")
    src = tmp_path / "stockanalyzer" / "analysis" / "orb.py"
    src.parent.mkdir(parents=True)
    helpers = "".join(f"\n\ndef helper_{i}(p):\n    return p * {i} + {i}\n" for i in range(12))
    src.write_text("from .daycard import x\n\nGAP = 0.02\n\ndef signal(p):\n    return p > GAP\n"
                   + helpers, encoding="utf-8")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    return tmp_path, run("rev-parse", "HEAD")


def test_a_moved_decision_file_is_compared_with_its_old_path(tmp_path):
    root, base = _repo(tmp_path)
    new = root / "stockanalyzer" / "setups" / "orb.py"
    new.parent.mkdir(parents=True)
    old = root / "stockanalyzer" / "analysis" / "orb.py"
    new.write_text(old.read_text(encoding="utf-8").replace(
        "from .daycard", "from ..analysis.daycard"), encoding="utf-8")
    old.unlink()
    gate.git("add", "-A", cwd=root)
    [item] = gate.static_scan(root, base)
    assert item["path"] == "stockanalyzer/setups/orb.py"
    assert item["moved_from"] == "stockanalyzer/analysis/orb.py"
    assert item["area"] == "core" and item["functions"] == []   # imports only: no change

    new.write_text(new.read_text(encoding="utf-8").replace("0.02", "0.03"), encoding="utf-8")
    [item] = gate.static_scan(root, base)
    assert item["functions"] == ["GAP (changed)"]                 # a move can't hide an edit

    new.write_text("def signal(p):\n    return True\n", encoding="utf-8")   # a rewrite:
    items = {i["path"]: i for i in gate.static_scan(root, base)}          # delete + add
    assert "signal (removed)" in items["stockanalyzer/analysis/orb.py"]["functions"]
    assert "signal (added)" in items["stockanalyzer/setups/orb.py"]["functions"]


_REVERSAL = ('REVERSAL_VARIANTS: list[C] = [\n    C("rev-trend-touch", "with_trend", "touch"),\n'
             '    C("rev-strong-touch", "strong_support", "touch"),\n]\n')


def test_variants_are_read_from_every_variants_list():
    assert gate._variants(_REVERSAL) == ["rev-strong-touch", "rev-trend-touch"]
    assert gate._variants('VARIANTS = [Cfg("sb-am-bias")]\n') == ["sb-am-bias"]
    assert gate._variants("GAP_MIN_PCT = 0.02\n") == []                 # orb: no variants


def test_adding_or_removing_a_setup_or_variant_is_reported_but_a_move_is_not():
    base = gate.setup_inventory({"stockanalyzer/analysis/orb.py": "X = 1\n",
                                 "stockanalyzer/analysis/reversal.py": _REVERSAL})
    moved = gate.setup_inventory({"stockanalyzer/setups/orb.py": "X = 1\n",
                                  "stockanalyzer/setups/reversal.py": _REVERSAL,
                                  "stockanalyzer/setups/base.py": "MIN_RR = 1.0\n",
                                  "stockanalyzer/setups/harness.py": "",
                                  "stockanalyzer/setups/__init__.py": ""})
    assert gate.inventory_diff(base, moved) == []                      # support files aren't setups

    grown = {**moved, "silver_bullet": ["sb-am-bias"], "reversal": ["rev-trend-touch"]}
    assert gate.inventory_diff(base, grown) == [
        "setup added: `silver_bullet` (variants: sb-am-bias)",
        "`reversal` variants removed: rev-strong-touch"]
    assert gate.inventory_diff(base, {"reversal": base["reversal"]}) == ["setup removed: `orb`"]


def test_setup_changes_compares_the_merge_base_with_the_working_tree(tmp_path):
    root, base = _repo(tmp_path)
    (root / "stockanalyzer" / "setups").mkdir(parents=True)
    gate.git("mv", "stockanalyzer/analysis/orb.py", "stockanalyzer/setups/orb.py", cwd=root)
    assert gate.setup_changes(root, base) == []                        # a move adds nothing
    (root / "stockanalyzer" / "setups" / "double_bottom.py").write_text(
        'VARIANTS = [Cfg("xfade-dbl-bottom")]\n', encoding="utf-8")     # untracked new file
    assert gate.setup_changes(root, base) == [
        "setup added: `double_bottom` (variants: xfade-dbl-bottom)"]


def test_defs_see_function_and_constant_changes_but_not_formatting():
    old = "_BOTS = (('a', 1),)\n\ndef f(x):\n    return x + 1\n"
    assert gate._defs(old)["f"][0] == gate._defs("def f(x):  return x+1\n")["f"][0]
    new = old.replace("x + 1", "x + 2").replace("1),)", "2),)")
    before, after = gate._defs(old), gate._defs(new)
    assert before["f"][0] != after["f"][0]
    assert before["_BOTS"][0] != after["_BOTS"][0]
    assert gate.SENSITIVE_CONSTS.match("_BOTS") and gate.SENSITIVE_CONSTS.match("_LIVE_MID_S")


def test_diff_lists_only_the_checks_that_moved_decision_fields_first():
    a = {"score": 70, "go": False, "checks": [["RSI", True, False, 4], ["ADX", True, False, 5]]}
    b = {"score": 72, "go": True, "checks": [["RSI", True, False, 8], ["ADX", True, False, 5]]}
    diff = gate._field_diff(a, b)
    assert diff[0] == "go: False → True"
    assert "checks[RSI]: [True, False, 4] → [True, False, 8]" in diff
    assert not any("ADX" in line for line in diff)


def test_flips_count_decisions_not_score_drift():
    a = {"x": {"go": False, "kind": "immediate", "score": 60, "bots": []},
         "y": {"go": True, "kind": "immediate", "score": 80, "bots": ["bot-GO"]}}
    b = {"x": {"go": False, "kind": "immediate", "score": 63, "bots": []},
         "y": {"go": False, "kind": "immediate", "score": 68, "bots": []}}
    assert gate._flips(a, b) == {"go": 1, "bots": 1}


def test_metric_regressions_respect_each_metrics_direction():
    base = {"win_rate": 75.0, "avg_result": 1.9, "rallies_missed": 52, "drops_caught_long": 2}
    better = {**base, "win_rate": 80.0, "rallies_missed": 40}
    worse = {**base, "avg_result": 1.5, "drops_caught_long": 3}
    assert gate.metric_regressions({"base": base, "change": better}) == []
    assert gate.metric_regressions({"base": base, "change": worse}) == [
        "avg_result: 1.9 → 1.5", "drops_caught_long: 2 → 3"]


def test_probe_reads_the_live_swing_bot_rules_from_app_py():
    bots = dict(probe._live_bots(ROOT))
    assert set(bots) == {"bot-GO", "bot-70"}          # bot-BRK retired 2026-11-26
    plan = SimpleNamespace(go=False, score=72, kind="immediate", actionable=True, emerging=None)
    assert bots["bot-70"](plan) and not bots["bot-GO"](plan)


def test_rule_table_covers_every_state_and_shows_each_threshold():
    probe._LIVE_BOTS = probe._live_bots(ROOT)
    table = probe.probe_bot_rules()
    assert len(table) == 3 * 2 * 2 * 2                    # kind × go × actionable × extended
    assert table["immediate|go=False|actionable=True|extended=False"]["by_score"] == [
        "0-69:-", "70-100:bot-70"]
    assert table["breakout_wait|go=False|actionable=True|extended=False"]["by_score"] == [
        "0-100:-"]                                     # no bot arms a breakout_wait now
    # The watch-only chokepoint: nothing fires on a non-actionable or extended plan.
    assert table["immediate|go=True|actionable=False|extended=False"]["by_score"] == ["0-100:-"]
    assert table["immediate|go=True|actionable=True|extended=True"]["by_score"] == ["0-100:-"]


def test_history_layer_blocks_on_existing_bots_and_renders_its_table():
    hist = {"bots": [{"bot-gap-fixed": {}}, {"bot-gap-fixed": {}, "sb-am-bias": {}}],
            "changed_bots": ["bot-gap-fixed", "sb-am-bias"], "regressions": [],
            "report": "# Replay A/B: **TRADES DIFFER, no regression**\n\n## Per bot\n| x |\n"}
    assert gate.history_moves(hist) == ["bot-gap-fixed"]      # a new setup is not a "move"
    ctx = {"verdict": "BLOCKED", "base": "b", "merge_base": "0" * 8, "branch": "x",
           "confirmed": False, "reasons": [], "static": [], "setups": [], "history": hist,
           "compare": {"sections": {}, "errors": {}, "summary": {}}}
    report = gate.render(ctx)
    assert "## 4. Real-history A/B: non-swing bots and setups" in report
    assert "Verdict: **TRADES DIFFER, no regression**" in report and "#### Per bot" in report


def _x(**changes):
    return dict(dict(trades=40, changed=40, uncosted=0, delta_usd=80.0, delta_mean=2.0, delta_p=.001,
                     delta_no_best=60.0, edge="positive", change="positive"), **changes)


DAYS = proof.sessions("2026-12-01", "2026-12-31")


def _hist(**bots):
    return {"all_days": True, "ctx": {"mode": "etf", "expected_dates": DAYS, "complete_dates": DAYS},
            "economics": bots, "cautious": bots, "unobserved": ["dormant"], "regressions": [], "noise": [],
            "changed_bots": [b for b, x in bots.items() if x["changed"]],
            "account": {k: {"net_usd": n, "drawdown": 5.0, "finished_bars": {"net_usd": n, "drawdown": 5.0}}
                        for k, n in (("base", 10.0), ("change", 12.0))}}


SIGNAL = {"path": "stockanalyzer/setups/x.py", "area": "core", "functions": ["signal (changed)"], "sensitive": []}
SEEN = dict(signals=proof.MIN_SIGNALS, days=proof.MIN_SIGNALS, matched=proof.MIN_SIGNALS, apart=[], unsure=[])
PARITY = {"problems": [], "window": [DAYS[0], DAYS[-1]], "tickers": sorted(gate.economics.MODES["etf"]), "copies": {},
          "bots": {"moved": SEEN}}
ACCOUNT = {"problems": [], "notes": ["the account check agrees"], "bots": ["moved"]}


def _judge(history, evidence, static=(), **changes):
    """Everything around the numbers is in order unless a test says otherwise."""
    own = {**PARITY, "window": [evidence.get("first_session"), evidence.get("last_session")]}
    given = dict(evidence=evidence, static=[SIGNAL, *static], history=history, algo_change=True, behavior=False,
                 edited=set(), worse=[], failed=[], known_tests={"tests/a.py", "tests/a.py::test_x"},
                 parity=own, timing=([], []), account=ACCOUNT, drifted=history["economics"],
                 ran=lambda test, cover, repaired: "")
    found, notes = gate.judge(**{**given, **changes})
    return found["correctness"], found["economics"], notes


def _proof(test="tests/a.py::test_x", covers="stockanalyzer/setups/x.py::signal", kind="invariant"):
    return dict(test=test, kind=kind, covers=[covers], why="holds for every bar")


FIX = {"claim": "correction", "because": {"moved": "why"}, "tests": {"moved": [_proof()]}}
CLAIM = {**FIX, "claim": "improvement", "family": ["moved"], "effect_usd": 1.0, "universe": "etf",
         "registered": "2026-11-30", "first_session": DAYS[0], "last_session": DAYS[-1]}


def test_a_shared_correction_passes_with_unmoved_and_dormant_bots():
    """The old gate asked every bot on the roster for 30 changed dates, so nothing could pass."""
    history = _hist(moved=_x(delta_usd=-50.0, change="negative", edge="negative"), still=_x(changed=0, delta_p=None))
    history["regressions"] = ["`moved` net R fell"]
    history["account"]["change"]["finished_bars"]["net_usd"] = -9.0
    correct, economic, notes = _judge(history, FIX)
    assert (correct, economic) == ([], [])
    text = " ".join(notes)
    assert "Regression rule: `moved`" in text and "+10.00 → -9.00" in text      # the cost stays in sight
    assert "nothing to judge: dormant" in text


def test_a_correction_must_explain_and_test_what_moved():
    history = _hist(moved=_x(), other=_x())
    correct, _, _ = _judge(history, FIX)
    assert [c for c in correct if "other" in c] == correct and len(correct) == 2
    assert "does not exist" in _judge(_hist(moved=_x()), {**FIX, "tests": {"moved": [_proof("tests/b.py")]}})[0][0]
    assert "fails" in _judge(_hist(moved=_x()), FIX, failed=["tests/a.py::test_x[1]"])[0][0]
    assert "No claim" in " ".join(_judge(_hist(), {})[0])
    assert "Use full history" in _judge({**_hist(moved=_x()), "all_days": False}, FIX)[0][0]
    assert _judge(_hist(), {"claim": "correction"})[0] == []                     # nothing moved, nothing owed


def test_code_no_replay_reaches_needs_its_own_evidence():
    static = [{"path": "stockanalyzer/brokers/router.py", "area": "core", "functions": ["f (changed)"], "sensitive": []},
              {"path": "app.py", "area": "execution", "functions": ["_run_bots (changed)"], "sensitive": ["_run_bots"]}]
    given = {"claim": "correction", "because": {}, "tests": {}}
    correct, _, _ = _judge(_hist(), given, static)
    assert len(correct) == 4 and any("stockanalyzer/brokers/" in c for c in correct)
    names = ("stockanalyzer/brokers/", "app.py")
    given = {**given, "because": dict.fromkeys(names, "why"), "tests": {
        names[0]: [_proof("tests/a.py", "stockanalyzer/brokers/router.py::f")],
        names[1]: [_proof("tests/a.py", "app.py::_run_bots")]}}
    assert _judge(_hist(), given, static)[0] == []


def test_a_named_test_says_what_it_covers_and_a_correction_may_rest_on_an_invariant():
    """A repair may be proven by a test that also passes on the old code, if it says so."""
    def why(entry, **changes):
        return _judge(_hist(moved=_x()), {**FIX, "tests": {"moved": [entry]}}, **changes)[0]
    assert why(_proof()) == []
    assert "does not say what it proves" in why("tests/a.py::test_x")[0]
    assert "does not say what it proves" in why({**_proof(), "why": " "})[0]
    assert "covers no changed code (stockanalyzer/costs.py::fee)" in why(_proof(covers="stockanalyzer/costs.py::fee"))[0]
    repair, name = _proof(kind="regression"), "tests/a.py::test_x"
    assert "was not run on the base" in why(repair)[0]
    assert "passes on the base too" in why(repair, on_base={name: "passes"})[0]
    # A missing import used to count as a fault caught.
    assert "cannot run on the base" in why(repair, on_base={name: "cannot run"})[0]
    given = {**FIX, "tests": {"moved": [repair]}}
    correct, _, notes = _judge(_hist(moved=_x()), given, on_base={name: "fails"})
    assert correct == [] and "fails on the base" in " ".join(notes)
    # The other half: the same test must pass on the change.
    assert "no complete passing run" in why(repair, on_base={name: "fails"}, verified=set())[0]
    # An invariant is never run on the base, and need not be.
    assert why(_proof(), on_base={name: "cannot run"}) == []


def test_a_regression_is_really_run_on_the_base(tmp_path):
    """Both tests pass on the change. Only the one that failed an assertion saw the old fault."""
    root, base = tmp_path / "root", tmp_path / "base"
    for tree, code in ((root, "def fee():\n    return 5\n\n\ndef new():\n    return 1\n"),
                       (base, "def fee():\n    return 0\n")):
        (tree / "tests").mkdir(parents=True)
        (tree / "desk.py").write_text(code)
    (root / "tests" / "test_fee.py").write_text(
        "def test_fee():\n    from desk import fee\n    assert fee() == 5\n\n\n"
        "def test_new():\n    from desk import new\n    assert new() == 1\n")
    caught, blind = (f"tests/test_fee.py::{n}" for n in ("test_fee", "test_new"))
    proofs = [_proof(t, kind="regression") for t in (caught, blind)]
    on_base = gate.prove_on_base(base, root, {"tests": {"moved": proofs}}, tmp_path)
    assert on_base == {caught: "fails", blind: "cannot run"}
    correct = _judge(_hist(moved=_x()), {**FIX, "tests": {"moved": proofs}}, known_tests={caught, blind},
                     verified={caught, blind}, on_base=on_base)[0]
    assert len(correct) == 1 and blind in correct[0]


OLD_DESK = """def fee(qty):
    if qty > 100:
        return 9
    return 5


def trade(qty):
    return 2 * fee(qty)


def other():
    return 1


LIMIT = 3


def allowed(n):
    return n < LIMIT
"""


def test_a_named_test_must_be_seen_to_run_the_change(tmp_path):
    """Until now any passing test could be cited: ``test_unrelated`` counted as proof for ``fee``."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "desk.py").write_text(OLD_DESK.replace("return 9", "return 8").replace("LIMIT = 3", "LIMIT = 4"))
    (tmp_path / "tests" / "test_desk.py").write_text(
        "import threading\n\nimport desk\nimport pytest\n\n\n"
        "@pytest.fixture(autouse=True)\ndef always():\n    desk.fee(200)\n\n\n"          # runs for every test
        "def test_direct():\n    assert desk.fee(200) == 8\n\n\n"
        "def test_indirect():\n    assert desk.trade(200) == 16\n\n\n"
        "def test_thread():\n    x = threading.Thread(target=desk.fee, args=(200,))\n    x.start()\n    x.join()\n\n\n"
        "def test_other_branch():\n    assert desk.fee(1) == 5\n\n\n"
        "def test_unrelated():\n    assert desk.other() == 1\n\n\n"
        "def test_limit():\n    assert desk.allowed(3)\n\n\n"
        "def test_skipped():\n    desk.fee(200)\n    pytest.skip('no')\n")
    names = {n: f"tests/test_desk.py::test_{n}" for n in ("direct", "indirect", "thread", "other_branch", "unrelated",
                                                          "limit", "skipped")}
    trace = gate.trace_tests(tmp_path, {"tests": {"moved": [_proof(t) for t in (*names.values(), "tests/test_desk.py")]}},
                             tmp_path)
    touched = {"desk.py": proof.new_lines(OLD_DESK, (tmp_path / "desk.py").read_text())}
    assert touched == {"desk.py": {3, 15}}
    static = [{"path": "desk.py", "area": "core", "functions": ["fee (changed)", "LIMIT (changed)"], "sensitive": []}]

    def why(test, name="fee", kind="invariant"):
        entry = _proof(test, f"desk.py::{name}", kind)
        found = _judge(_hist(moved=_x()), {**FIX, "tests": {"moved": [entry]}}, static, known_tests={test},
                       ran=lambda *a: proof.not_run(tmp_path, touched, trace, *a), on_base={test: "fails"})[0]
        return " ".join(found)
    for good in ("direct", "indirect", "thread"):
        assert why(names[good]) == "", good
    assert why("tests/test_desk.py") == ""                              # a whole file: what any of its tests runs
    for bad in ("other_branch", "unrelated", "limit"):
        assert "never runs a changed line of desk.py::fee" in why(names[bad]), bad
        assert "never runs" in why(names[bad], kind="regression")       # failing on the base doesn't replace it
    assert "left no trace" in why(names["skipped"])
    # A changed value is proven by the line that reads it.
    assert why(names["limit"], "LIMIT") == "" and "never reads desk.py::LIMIT" in why(names["direct"], "LIMIT")
    assert "was not traced" in " ".join(_judge(_hist(moved=_x()), FIX, ran=None)[0])


def _seen(lines=(), starts=(), path="desk.py"):
    return {"t": {"lines": {path: list(lines)}, "starts": {path: list(starts)}}}


def test_lines_taken_away_and_methods_are_told_apart(tmp_path):
    def why(old, new, trace, name="Desk", repaired=False):
        (tmp_path / "desk.py").write_text(new)
        return proof.not_run(tmp_path, {"desk.py": proof.new_lines(old, new)}, trace, "t", f"desk.py::{name}", repaired)
    old = ("class Desk:\n    def __init__(self):\n        self.n = 1\n\n"
           "    def sell(self):\n        if self.n < 1:\n            return 0\n        return 5\n")
    guard = old.replace("        if self.n < 1:\n            return 0\n", "")
    assert why(old, guard, _seen([6], [5])) == ""                       # the guard went: running ``sell`` shows it
    assert "never runs" in why(old, guard, _seen([3], [2]))             # the constructor alone doesn't
    # A comment in a method that does what it did is no change a test could run.
    commented = guard.replace("        self.n = 1\n", "        # one\n        self.n = 1\n")
    assert "never runs" in why(old, commented, _seen([4], [2])) and why(old, commented, _seen([], [6])) == ""
    header = old.replace("def sell(self):", "def sell(self, qty=1):")
    assert why(old, header, _seen([6], [5])) == "" and "never runs" in why(old, header, _seen([3], [2]))
    assert "no code of its own left" in why(old, "X = 1\n", _seen([1], [1]))


def test_a_value_read_elsewhere_needs_a_test_that_failed_on_the_base(tmp_path):
    """Many modules have ``VARIANTS``, so reading one doesn't show which. Failing on the base does."""
    (tmp_path / "desk.py").write_text("VARIANTS = [2]\n")
    (tmp_path / "user.py").write_text("import desk\n\n\ndef run():\n    return desk.VARIANTS\n")

    def why(trace, repaired):
        return proof.not_run(tmp_path, {"desk.py": {1}}, trace, "t", "desk.py::VARIANTS", repaired)
    reads = _seen([5], [4], "user.py")
    assert why(reads, True) == "" and "cite a regression" in why(reads, False)
    assert "never reads" in why(_seen([], [4], "user.py"), True)


@pytest.mark.parametrize("cases, said", [
    ('<testcase name="a"><failure message="assert 1 == 2"/></testcase>', "fails"),
    ('<testcase name="a"><failure message="Failed: DID NOT RAISE"/></testcase>', "fails"),
    ('<testcase name="a"><failure message="AttributeError: no such name"/></testcase>', "cannot run"),
    ('<testcase name="a"><failure message="Failed: Timeout &gt;10.0s"/></testcase>', "cannot run"),
    ('<testcase name="a">', "cannot run"),                              # died while writing
    ('<testcase name="a"><error message="collection failure"/></testcase>', "cannot run"),
    ('<testcase name="a"/><testcase name="b"><skipped/></testcase>', "cannot run"),
    ('<testcase name="a"/>', "passes"), ("", "cannot run")])
def test_only_a_failed_assertion_shows_the_old_fault(tmp_path, cases, said):
    report = tmp_path / "r.xml"
    assert proof.base_outcome(report) == "cannot run"
    report.write_text(f"<testsuite>{cases}</testsuite>")
    assert proof.base_outcome(report) == said


def test_an_improvement_is_judged_on_the_family_it_declared():
    claim, bots = CLAIM, dict.fromkeys(["moved", *"abcdefghij"], SEEN)
    assert _judge(_hist(moved=_x()), claim)[1] == []

    def why(**changes):
        return _judge(_hist(moved=_x(**changes)), claim)[1][0]
    assert "inconclusive, 12 of 30" in why(changed=12)
    assert "no measured difference" in why(delta_p=.2)
    assert "under the declared 1 $" in why(delta_mean=.4)
    assert "worse than before" in why(delta_mean=-2.0)
    assert "one date" in why(delta_no_best=-3.0)
    assert "uncertain on its own result" in why(edge="uncertain")
    # every candidate counts, also one that never traded
    wide = {**claim, "family": list(bots)}
    assert "no measured difference (Holm p 0.110)" in _judge(
        _hist(moved=_x(delta_p=.01)), wide, parity={**PARITY, "bots": bots})[1][0]
    # the shared account and the regression rule still hold a claimed improvement
    history = _hist(moved=_x())
    history["account"]["change"]["finished_bars"]["drawdown"] = 9.0
    assert "drawdown 5.00 → 9.00" in _judge(history, claim)[1][0]


@pytest.mark.parametrize("name", ["rev-strong-touch", "bot-gap-mgd", "bot-gap-score"])
def test_an_unreliable_replay_cannot_promote_live_bots(name):
    claim = {**CLAIM, "family": [name], "because": {name: "why"}, "tests": {name: [_proof()]}}
    correct, economic, _ = _judge(_hist(**{name: _x()}), claim, parity={**PARITY, "bots": {name: SEEN}})
    assert not correct and "unfinished bar" in economic[0] and len(economic) == 1


@pytest.mark.parametrize("name", ["xfade-dbl-bottom", "xfade-chop", "bot-GO", "xfade-brand-new"])
def test_a_bot_nobody_compared_with_the_worker_cannot_be_promoted(name):
    """Twelve matches of December used to be written into the code and passed any later version
    of ``xfade-dbl-bottom``. Not being a known mismatch is no proof of a match either."""
    claim = {**CLAIM, "family": [name], "because": {name: "why"}, "tests": {name: [_proof()]}}

    def why(parity):
        return _judge(_hist(**{name: _x()}), claim, parity=parity)[1]
    assert "No parity evidence" in why(None)[0]
    assert "agree on 0 distinct signals" in why({**PARITY, "bots": {}})[0]
    assert "agree on 12 distinct signals" in why({**PARITY, "bots": {name: {**SEEN, "signals": 12}}})[0]
    assert "does not count: made with other code" in why({**PARITY, "problems": ["made with other code"]})[0]
    assert "leaves out SOXL" in why({**PARITY, "tickers": ["NBIZ", "SNDQ", "SNXX"]})[0]


def test_an_improvement_needs_its_declared_universe_and_the_finished_bar_book():
    claim = CLAIM
    history = _hist(moved=_x())
    history["account"]["change"]["net_usd"] = -50
    assert not _judge(history, claim)[1]  # mixed book is diagnostic
    for ran, all_days in (("full", True), ("custom", True), ("etf", False)):
        other = {**history, "ctx": {**history["ctx"], "mode": ran}, "all_days": all_days}
        assert "the universe it named beforehand (etf)" in _judge(other, claim)[1][0]
    del history["account"]["change"]["finished_bars"]
    assert "Missing finished-bar" in _judge(history, claim)[1][0]


@pytest.mark.parametrize("account, said", [
    (None, "Nobody held the shared account"), ({}, "can't be read"), ([], "can't be read"), ("agrees", "can't be read"),
    (_hist()["account"], "can't be read"),               # the replay's own account is no check of itself
    ({**ACCOUNT, "problems": None}, "can't be read"), ({"problems": [], "notes": []}, "can't be read"),
    ({**ACCOUNT, "problems": ["Account check: made with other code."]}, "made with other code"),
    ({**ACCOUNT, "bots": []}, "saw no order of it")])
def test_an_improvement_needs_an_independent_account_and_a_correction_does_not(account, said):
    """``judge`` once read the replay's account in place of the check: every improvement crashed,
    and the check was never looked at."""
    history = _hist(moved=_x())
    _, economic, notes = _judge(history, CLAIM)
    assert economic == [] and ACCOUNT["notes"][0] in notes                       # the positive control
    correct, economic, _ = _judge(history, CLAIM, account=account)
    assert correct == [] and len(economic) == 1 and said in economic[0]
    assert _judge(history, FIX, account=account)[:2] == ([], [])


NO_NUMBER = {"net_usd": float("nan"), "drawdown": 5.0}


@pytest.mark.parametrize("shared", [
    ["no sides"], {"base": {"net_usd": 1.0, "drawdown": 0.0}}, {"base": {}, "change": {}},
    {"base": NO_NUMBER, "change": NO_NUMBER},
    {**_hist()["account"], "change": {"net_usd": 12.0, "drawdown": 5.0, "finished_bars": NO_NUMBER}}])
def test_a_shared_account_without_usable_dollars_holds_either_claim(shared):
    history = {**_hist(moved=_x()), "account": shared}
    for claim in (FIX, CLAIM):
        correct = _judge(history, claim)[0]
        assert len(correct) == 1 and "Unusable shared account" in correct[0]


def test_the_evidence_file_is_checked(tmp_path):
    import json

    def read(text):
        path = tmp_path / "e.json"
        path.write_text(text, encoding="utf-8")
        return gate.read_evidence(str(path))
    assert gate.read_evidence(None) == {}
    valid = dict(claim="improvement", family=["a"], effect_usd=1.0, universe="etf", registered="2026-12-30")
    assert read(json.dumps(valid))["family"] == ["a"]
    for patch in (dict(family=["a", "a"]), dict(effect_usd=float("inf")), dict(registered="foo"),
                  dict(family=[" "]), dict(min_changed=0), dict(universe="mine"), dict(universe=None),
                  dict(first_session="soon"), dict(first_session="2027-02-01", last_session="2027-01-04")):
        with pytest.raises(ValueError, match="evidence"):
            read(json.dumps({**valid, **patch}))
    both = read('{"claim": "correction", "because": {"a, b": "why"}, "tests": {"a": ["t"]}}')
    assert both["because"] == {"a": "why", "b": "why"} and both["tests"] == {"a": ["t"]}
    for bad in ('{}', '{"claim": "improvement", "family": ["a"]}', '{"claim": "correction", "tests": ["t"]}'):
        with pytest.raises(ValueError, match="evidence"):
            read(bad)


def test_skipped_proofs_do_not_clear_a_correction(tmp_path):
    report = tmp_path / "results.xml"
    report.write_text('<testsuite><testcase classname="tests.a" name="test_x[a]"/>'
                      '<testcase classname="tests.a" name="test_x[b]"><skipped/></testcase>'
                      '<testcase classname="tests.a" name="test_y"/></testsuite>')
    verified = set(gate.verified_tests(report))
    assert verified == {"tests/a.py::test_y"}
    assert "no complete passing run" in _judge(_hist(moved=_x()), FIX, verified=verified)[0][0]


def test_named_tests_are_found_in_the_tree():
    names = gate.test_names(ROOT)
    assert {"tests/test_algo_gate.py", "tests/test_algo_gate.py::test_named_tests_are_found_in_the_tree"} <= names


def test_the_default_base_is_where_work_merges():
    assert gate.default_base(["origin/dev", "origin/devel", "origin/master"]) == "origin/devel"
    assert gate.default_base(["origin/dev", "origin/master"]) == "origin/dev"
    assert gate.default_base([]) == "origin/master"
