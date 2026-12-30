"""The algorithm-regression gate's own logic (scripts/algo_gate.py, algo_probe.py).

The end-to-end run needs two source trees and ~2 minutes, so it is exercised by
running the gate itself; these pin the pure pieces it decides with.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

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


def _hist(**bots):
    return {"all_days": True, "economics": bots, "unobserved": ["dormant"], "regressions": [], "noise": [],
            "changed_bots": [b for b, x in bots.items() if x["changed"]],
            "account": {"base": {"net_usd": 10.0, "drawdown": 5.0}, "change": {"net_usd": 12.0, "drawdown": 5.0}}}


def _judge(history, evidence, static=(), **changes):
    given = dict(evidence=evidence, static=list(static), history=history, algo_change=True, behavior=False,
                 edited=set(), worse=[], failed=[], known_tests={"tests/a.py", "tests/a.py::test_x"})
    found, notes = gate.judge(**{**given, **changes})
    return found["correctness"], found["economics"], notes


FIX = {"claim": "correction", "because": {"moved": "why"}, "tests": {"moved": ["tests/a.py::test_x"]}}


def test_a_shared_correction_passes_with_unmoved_and_dormant_bots():
    """The old gate asked every bot on the roster for 30 changed dates, so nothing could pass."""
    history = _hist(moved=_x(delta_usd=-50.0, change="negative", edge="negative"), still=_x(changed=0, delta_p=None))
    history["regressions"] = ["`moved` net R fell"]
    history["account"]["change"]["net_usd"] = -9.0
    correct, economic, notes = _judge(history, FIX)
    assert (correct, economic) == ([], [])
    text = " ".join(notes)
    assert "Regression rule: `moved`" in text and "+10.00 → -9.00" in text      # the cost stays in sight
    assert "nothing to judge: dormant" in text


def test_a_correction_must_explain_and_test_what_moved():
    history = _hist(moved=_x(), other=_x())
    correct, _, _ = _judge(history, FIX)
    assert [c for c in correct if "other" in c] == correct and len(correct) == 2
    assert "does not exist" in _judge(_hist(moved=_x()), {**FIX, "tests": {"moved": ["tests/b.py"]}})[0][0]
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
    given = {**given, "because": dict.fromkeys(names, "why"), "tests": dict.fromkeys(names, ["tests/a.py"])}
    assert _judge(_hist(), given, static)[0] == []


def test_an_improvement_is_judged_on_the_family_it_declared():
    claim = {**FIX, "claim": "improvement", "family": ["moved"], "effect_usd": 1.0, "registered": "2026-12-30"}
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
    wide = {**claim, "family": ["moved", *"abcdefghij"]}
    assert "no measured difference (Holm p 0.110)" in _judge(_hist(moved=_x(delta_p=.01)), wide)[1][0]
    # the shared account and the regression rule still hold a claimed improvement
    history = _hist(moved=_x())
    history["account"]["change"]["drawdown"] = 9.0
    assert "drawdown 5.00 → 9.00" in _judge(history, claim)[1][0]


def test_the_evidence_file_is_checked(tmp_path):
    def read(text):
        path = tmp_path / "e.json"
        path.write_text(text, encoding="utf-8")
        return gate.read_evidence(str(path))
    assert gate.read_evidence(None) == {}
    both = read('{"claim": "correction", "because": {"a, b": "why"}, "tests": {"a": ["t"]}}')
    assert both["because"] == {"a": "why", "b": "why"} and both["tests"] == {"a": ["t"]}
    for bad in ('{}', '{"claim": "improvement", "family": ["a"]}', '{"claim": "correction", "tests": ["t"]}'):
        with pytest.raises(ValueError, match="evidence"):
            read(bad)


def test_named_tests_are_found_in_the_tree():
    names = gate.test_names(ROOT)
    assert {"tests/test_algo_gate.py", "tests/test_algo_gate.py::test_named_tests_are_found_in_the_tree"} <= names


def test_the_default_base_is_where_work_merges():
    assert gate.default_base(["origin/dev", "origin/devel", "origin/master"]) == "origin/devel"
    assert gate.default_base(["origin/dev", "origin/master"]) == "origin/dev"
    assert gate.default_base([]) == "origin/master"
