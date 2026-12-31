"""Algorithm-regression gate: does this change touch the trading algorithm?

Compares the working tree (the change) against the merge-base with a base branch
in three layers, so it catches changes that never edit an "algorithm" file:

1. **Static** — which changed files/functions sit on the decision path:
   core decision code (incl. every setup in ``setups/``), its inputs, bot
   execution, or the simulators. A moved file is compared with its old path. Any
   setup or variant added, removed or renamed is an algorithm change by itself.
2. **Behavioral** — ``scripts/algo_probe.py`` runs the real decision stack on
   frozen in-repo data for BOTH trees; any different plan, bot verdict or
   backtest outcome is an algorithm change, whatever file caused it.
3. **Confirmed mode** (``--confirmed-algo-change``, only after the user has
   explicitly confirmed the change is meant to alter the algorithm) — also runs
   the full pytest suite on both trees and fails on any NEW failure or on a missing
   ``algolab/LEARNINGS.md`` entry. Then it judges two things apart, from the claim in
   ``--evidence``: is the change CORRECT (everything that moved is explained and pinned
   by a test), and, only if it claims so, is it an IMPROVEMENT (``docs/algo-gate.md``).

Verdicts (exit code): PASS (0) · BLOCKED (1, algorithm change without
confirmation) · HOLD (1, needs research) · FAIL (1, engineering failure) · ERROR (2).

    python scripts/algo_gate.py [--base origin/devel] [--full-suite]
                                [--confirmed-algo-change] [--report out.md] [--keep-json DIR]
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from functools import partial
from pathlib import Path

if __package__:
    from . import algo_economics as economics, algo_evidence as proof
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import algo_economics as economics
    import algo_evidence as proof

# --------------------------------------------------------------------------- #
# What counts as "the algorithm".
# --------------------------------------------------------------------------- #
# Every setup is part of the algorithm. The book's net result depends on which
# setups exist, so adding, removing or renaming a setup or one of its variants is
# an algorithm change, even before a bot trades it (user policy, 2026-10-31). All
# of setups/ is core decision code; only its backtest harness is a simulator.
SETUPS_DIR = "stockanalyzer/setups/"
SETUP_SUPPORT = {"__init__.py", "base.py", "harness.py"}       # in setups/, not setups
LEGACY_SETUPS = ("stockanalyzer/analysis/orb.py", "stockanalyzer/analysis/reversal.py")
CORE = ("stockanalyzer/costs.py", "stockanalyzer/scored_bots.py", "stockanalyzer/sectors.py",
        "stockanalyzer/db/repositories/trades.py", "stockanalyzer/portfoliobots/",
        "stockanalyzer/brokers/", "stockanalyzer/etf_links.py", "stockanalyzer/bot_switches.py",
        "stockanalyzer/data/schedule.py", "stockanalyzer/bar_archive.py", "stockanalyzer/replay_scan.py",
        # which bots exist, and the stored switches, links, positions and fills they act on
        "stockanalyzer/traders.py", "stockanalyzer/db/repositories/bot_switches.py",
        "stockanalyzer/db/repositories/etf_links.py", "stockanalyzer/db/repositories/portfolio_bots.py",
        "stockanalyzer/db/repositories/broker_ledger.py",
        "scripts/algo_economics.py", "scripts/algo_replay_ab.py", "scripts/algo_gate.py",
        "scripts/algo_probe.py", "scripts/algo_evidence.py", "scripts/live_parity.py",
        "scripts/account_check.py", "scripts/algo_trace.py", "scripts/parity_archive.py",
        "stockanalyzer/analysis/", "stockanalyzer/explain/", "stockanalyzer/verdict/",
        "stockanalyzer/sentiment/", "stockanalyzer/strategy.py", SETUPS_DIR)
INPUTS = ("stockanalyzer/data/", "stockanalyzer/pipeline.py", "stockanalyzer/session.py",
          "stockanalyzer/db/repositories/ohlcv.py", "stockanalyzer/db/repositories/api_cache.py")
EXECUTION = ("app.py", "stockanalyzer/radar_worker.py", "stockanalyzer/setup_bots.py",
             "stockanalyzer/virtualbook.py",
             "stockanalyzer/papertrade.py", "stockanalyzer/swingwatch.py",
             "stockanalyzer/manage.py", "stockanalyzer/db/repositories/swingwatch.py")
SIMULATORS = ("stockanalyzer/replay.py", "backtest.py", "daytrade_backtest.py",
              "stockanalyzer/setups/harness.py")

# Functions pinned by tests/test_bot_execution_restore.py plus the other entry
# points that open, manage or mark positions.
SENSITIVE_FUNCS = {
    "_quiet_price", "_radar_panel", "_radar_body", "_portfolio_panel", "_run_bots",
    "_run_gap_bots", "_run_reversal_bots", "_radar_plan", "_radar_tier", "_sidebar",
    "_opening_range", "_live_mid_frame", "_refresh_live_shared", "_quiet_sentiment",
    "run_forever", "process_analysis", "build_radar_plan", "run_automatic_bots",
    "run_reversal_bots", "run_cycle", "open_position", "mark", "manage",
}
# Calls that place, manage, mark or record a trade, or set a bot's cadence.
SENSITIVE_CALLS = re.compile(
    r"open_position|virtualbook\.(mark|manage)|_run_bots|_run_gap_bots|_run_reversal_bots|"
    r"process_analysis|run_automatic_bots|run_reversal_bots|claim_notice|papertrade\.record|"
    r"run_every")
SENSITIVE_CONSTS = re.compile(r"^(_BOTS|SWING_BOTS|GAP_BOTS|_RADAR_TIERS|_RADAR_REFRESH_S|"
                              r"_LIVE_\w+_S|_ENGINE_REFRESH_S|REVERSAL_VARIANTS)$")

# Backtest headline metrics and which direction is "better".
HIGHER_IS_BETTER = {"win_rate", "avg_result", "total_result", "rallies_caught", "chop_passed"}
LOWER_IS_BETTER = {"rallies_missed", "drops_caught_long"}


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def _area(path: str) -> str | None:
    if path in SIMULATORS:              # exact files first: the harness sits in setups/
        return "simulator"
    for name, prefixes in (("core", CORE), ("inputs", INPUTS), ("execution", EXECUTION),
                           ("simulator", SIMULATORS)):
        if any(path == p or path.startswith(p) for p in prefixes):
            return name
    return None


# --------------------------------------------------------------------------- #
# Setup inventory — which setups and variants exist on each side.
# --------------------------------------------------------------------------- #
def _is_setup(path: str) -> bool:
    if path in LEGACY_SETUPS:
        return True
    rest = path[len(SETUPS_DIR):] if path.startswith(SETUPS_DIR) else None
    return bool(rest and rest.endswith(".py") and "/" not in rest
                and rest not in SETUP_SUPPORT)


def _variants(source: str) -> list[str]:
    """Variant names a setup module declares: the first string of each row in any
    top-level ``*VARIANTS`` list (``ReversalConfig("rev-trend-touch", ...)``)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ["<unparseable>"]
    names = []
    for node in tree.body:
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if not any(isinstance(t, ast.Name) and t.id.endswith("VARIANTS") for t in targets):
            continue
        for row in getattr(node.value, "elts", []):
            first = row.args[0] if isinstance(row, ast.Call) and row.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.append(first.value)
    return sorted(names)


def setup_inventory(files: dict[str, str]) -> dict[str, list[str]]:
    """{setup name: [variant names]} from {path: source}. A setup is keyed by its
    module name, so moving it (analysis/orb.py -> setups/orb.py) is not a change."""
    return {Path(p).stem: _variants(src) for p, src in files.items() if _is_setup(p)}


def inventory_diff(base: dict[str, list[str]], change: dict[str, list[str]]) -> list[str]:
    """Plain-English lines for every setup or variant added or removed."""
    out = []
    for name in sorted(set(change) - set(base)):
        rows = f" (variants: {', '.join(change[name])})" if change[name] else ""
        out.append(f"setup added: `{name}`{rows}")
    for name in sorted(set(base) - set(change)):
        out.append(f"setup removed: `{name}`")
    for name in sorted(set(base) & set(change)):
        added = sorted(set(change[name]) - set(base[name]))
        gone = sorted(set(base[name]) - set(change[name]))
        if added:
            out.append(f"`{name}` variants added: {', '.join(added)}")
        if gone:
            out.append(f"`{name}` variants removed: {', '.join(gone)}")
    return out


def setup_changes(root: Path, merge_base: str) -> list[str]:
    """Compare the setup inventory at the merge-base with the working tree."""
    base_paths = git("ls-tree", "-r", "--name-only", merge_base, cwd=root).splitlines()
    base = setup_inventory({p: git("show", f"{merge_base}:{p}", cwd=root)
                            for p in base_paths if _is_setup(p)})
    now_paths = set(git("ls-files", cwd=root).splitlines()) | set(
        git("ls-files", "--others", "--exclude-standard", cwd=root).splitlines())
    change = setup_inventory({p: (root / p).read_text(encoding="utf-8")
                              for p in now_paths if _is_setup(p) and (root / p).exists()})
    return inventory_diff(base, change)


# --------------------------------------------------------------------------- #
# Layer 1 — static.
# --------------------------------------------------------------------------- #
def _defs(source: str | None) -> dict[str, tuple[str, str]]:
    """Top-level name -> (normalized AST dump, source) for functions/classes/assignments."""
    if not source:
        return {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {"<unparseable>": ("", source)}
    out = {}
    for node in tree.body:
        names = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
        for name in names:
            out[name] = (ast.dump(node, include_attributes=False),
                         ast.get_source_segment(source, node) or "")
    return out


def _changed(root: Path, merge_base: str) -> dict[str, str]:
    """Changed path -> its path at the merge-base. A moved file keeps its old path,
    so it is compared with what it was, not reported as all-new code."""
    out = {}
    for line in git("diff", "--name-status", "-M", merge_base, cwd=root).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0][:1] in ("R", "C"):
            out[parts[2]] = parts[1]
        elif len(parts) >= 2:
            out[parts[1]] = parts[1]
    return out


def static_scan(root: Path, merge_base: str) -> list[dict]:
    changed = _changed(root, merge_base)
    untracked = git("ls-files", "--others", "--exclude-standard", cwd=root).splitlines()
    changed.update({p: p for p in untracked if p.endswith(".py")})
    findings = []
    for path in sorted(changed):
        was = changed[path]
        area = _area(path) or _area(was)
        if area is None:
            continue
        item = {"path": path, "area": area, "functions": [], "sensitive": []}
        if was != path:
            item["moved_from"] = was
        if path.endswith(".py"):
            try:
                old = git("show", f"{merge_base}:{was}", cwd=root)
            except subprocess.CalledProcessError:
                old = None
            new_file = root / path
            new = new_file.read_text(encoding="utf-8") if new_file.exists() else None
            before, after = _defs(old), _defs(new)
            for name in sorted(set(before) | set(after)):
                if before.get(name, ("",))[0] == after.get(name, ("",))[0]:
                    continue
                state = ("added" if name not in before else
                         "removed" if name not in after else "changed")
                item["functions"].append(f"{name} ({state})")
                body = (before.get(name) or ("", ""))[1] + (after.get(name) or ("", ""))[1]
                if (name in SENSITIVE_FUNCS or SENSITIVE_CONSTS.match(name)
                        or (state == "changed" and SENSITIVE_CALLS.search(body))):
                    item["sensitive"].append(name)
        if area == "core" and (not path.endswith(".py") or not item["functions"] and
                               path.startswith("stockanalyzer/portfoliobots/")):
            item["sensitive"].append("portfolio input or module")
        findings.append(item)
    return findings


# --------------------------------------------------------------------------- #
# Layer 2 — behavioral.
# --------------------------------------------------------------------------- #
def run_probe(probe: Path, tree: Path, out: Path) -> dict:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, str(probe), "--root", str(tree), "--out", str(out)],
                          cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"probe failed in {tree}:\n{proc.stderr[-2000:]}")
    return json.loads(out.read_text(encoding="utf-8"))


# Decision fields first, so the first few diffs in a report are the ones that matter.
_PRIORITY = ("go", "kind", "verdict", "bots", "swing_bots", "orb", "score", "status", "result",
             "setup", "actionable", "extended")


def _named(rows) -> dict | None:
    """[[name, ...], ...] (checks, reversal variants) -> {name: rest}, else None."""
    if isinstance(rows, list) and rows and all(
            isinstance(r, list) and r and isinstance(r[0], str) for r in rows):
        return {r[0]: r[1:] for r in rows}
    return None


def _field_diff(a, b) -> list[str]:
    if not isinstance(a, dict) or not isinstance(b, dict):
        return [f"{a!r} → {b!r}"]
    keys = sorted(set(a) | set(b), key=lambda k: (k not in _PRIORITY,
                                                   _PRIORITY.index(k) if k in _PRIORITY else 0, k))
    out = []
    for k in keys:
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        nx, ny = _named(x), _named(y)
        if nx is not None and ny is not None:            # only the entries that moved
            out += [f"{k}[{n}]: {nx.get(n)!r} → {ny.get(n)!r}"
                    for n in sorted(set(nx) | set(ny)) if nx.get(n) != ny.get(n)]
        else:
            out.append(f"{k}: {x!r} → {y!r}")
    return out


def _flips(a: dict, b: dict) -> dict[str, int]:
    """How many outputs changed an actual DECISION, not just a score or a level."""
    out: dict[str, int] = {}
    for key in ("go", "kind", "bots", "by_score", "swing_bots", "orb", "reversals", "verdict",
                "status"):
        n = sum(1 for k in set(a) & set(b) if isinstance(a[k], dict) and isinstance(b[k], dict)
                and key in a[k] and a[k].get(key) != b[k].get(key))
        if n:
            out[key] = n
    missing = len(set(a) ^ set(b)) + sum(1 for k in set(a) & set(b) if (a[k] is None) != (b[k] is None))
    if missing:
        out["appeared/disappeared"] = missing
    return out


def compare(base: dict, head: dict) -> dict:
    out: dict = {"sections": {}, "errors": {}}
    for side, data in (("base", base), ("change", head)):
        for name, err in (data.get("errors") or {}).items():
            out["errors"][f"{side}:{name}"] = err.strip().splitlines()[-1]
    for section in ("plans", "bot_rules", "replay"):
        a, b = base.get(section) or {}, head.get(section) or {}
        diffs = {k: _field_diff(a.get(k), b.get(k)) for k in sorted(set(a) | set(b))
                 if a.get(k) != b.get(k)}
        out["sections"][section] = {"total": len(set(a) | set(b)), "changed": diffs,
                                    "flips": _flips(a, b)}
    a = (base.get("backtest") or {}).get("rows", {})
    b = (head.get("backtest") or {}).get("rows", {})
    diffs = {k: _field_diff(a.get(k), b.get(k)) for k in sorted(set(a) | set(b))
             if a.get(k) != b.get(k)}
    out["sections"]["backtest"] = {"total": len(set(a) | set(b)), "changed": diffs,
                                   "flips": _flips(a, b)}
    out["summary"] = {"base": (base.get("backtest") or {}).get("summary"),
                      "change": (head.get("backtest") or {}).get("summary")}
    return out


def metric_regressions(summary: dict) -> list[str]:
    base, head = summary.get("base") or {}, summary.get("change") or {}
    worse = []
    for key in sorted(HIGHER_IS_BETTER | LOWER_IS_BETTER):
        x, y = base.get(key), head.get(key)
        if x is None or y is None:
            if x != y:
                worse.append(f"{key}: {x} → {y} (missing on one side)")
            continue
        if (key in HIGHER_IS_BETTER and y < x) or (key in LOWER_IS_BETTER and y > x):
            worse.append(f"{key}: {x} → {y}")
    return worse


# --------------------------------------------------------------------------- #
# Layer 3 — full test suite on both trees (confirmed mode).
# --------------------------------------------------------------------------- #
def verified_tests(report: Path) -> list[str]:
    """Only credit a file or test when every collected case in it passed."""
    from xml.etree import ElementTree
    seen, incomplete = set(), set()
    for case in ElementTree.parse(report).iter("testcase"):
        # Pytest's default JUnit classname is tests.module[.Class].
        parts = case.get("classname", "").split(".")
        if len(parts) < 2 or parts[0] != "tests":
            continue
        filename = f"tests/{parts[1]}.py"
        name = case.get("name", "").split("[", 1)[0]
        pins = {filename, "::".join([filename, *parts[2:], name])}
        seen.update(pins)
        if any(case.find(k) is not None for k in ("skipped", "failure", "error")):
            incomplete.update(pins)
    return sorted(seen - incomplete)


def _test_env(tree: Path, scratch: Path) -> dict:
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "STOCKANALYZER_DB": f"sqlite:///{(scratch / (tree.name + '-test.db')).as_posix()}"}


def prove_on_base(base_tree: Path, root: Path, evidence: dict, scratch: Path) -> dict[str, str]:
    """{test: "fails" | "passes" | "cannot run"}: every test cited as a ``regression``, as the
    change wrote it, run against the base's code. Call it after the base's own suite."""
    wanted = {proof.cited(x) for found in evidence.get("tests", {}).values() for x in found
              if isinstance(x, dict) and x.get("kind") == "regression"}
    out = {}
    for name in sorted(wanted & test_names(root)):
        file = name.split("::")[0]
        shutil.copy(root / file, base_tree / file)
        report = (scratch / "base-proof.xml").resolve()
        report.unlink(missing_ok=True)
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir",
                        str(base_tree.resolve()), "--junitxml", str(report), name], cwd=base_tree,
                       env=_test_env(base_tree, scratch), capture_output=True, text=True, encoding="utf-8")
        out[name] = proof.base_outcome(report)
    return out


def trace_tests(root: Path, evidence: dict, scratch: Path) -> dict:
    """Run every cited test once more on the change and note the lines each one runs
    (``algo_trace.py``): ``{test id: {"lines": {path: [line]}, "starts": ...}}``."""
    wanted = {proof.cited(x) for found in evidence.get("tests", {}).values() for x in found} & test_names(root)
    if not wanted:
        return {}
    out = (scratch / "trace.json").resolve()
    out.unlink(missing_ok=True)
    env = {**_test_env(root, scratch), "ALGO_TRACE_OUT": str(out), "PYTHONPATH": os.pathsep.join(
        filter(None, (str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH"))))}
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "algo_trace",
                           "--rootdir", str(root.resolve()), *sorted(wanted)],
                          cwd=root, env=env, capture_output=True, text=True, encoding="utf-8")
    if not out.exists():
        print(f"[algo-gate] tests could not be traced: {proc.stdout[-600:]} {proc.stderr[-600:]}", file=sys.stderr)
        return {}
    return json.loads(out.read_text(encoding="utf-8"))


def run_pytest(tree: Path, scratch: Path) -> dict:
    env = _test_env(tree, scratch)
    report = (scratch / (tree.name + "-tests.xml")).resolve()
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf",
                           "--rootdir", str(tree.resolve()), "--junitxml", str(report)],
                          cwd=tree, env=env, capture_output=True, text=True, encoding="utf-8")
    failed = sorted(set(re.findall(r"^FAILED (\S+)", proc.stdout, re.M)))
    if proc.returncode not in (0, 1) or (proc.returncode and not failed) or re.search(
            r"^ERROR |\b[1-9]\d* errors?\b", proc.stdout, re.M):
        raise RuntimeError(f"unusable test run (exit {proc.returncode}) "
                           f"{proc.stdout[-800:]} {proc.stderr[-400:]}")
    tail = (proc.stdout.strip().splitlines() or [""])[-1]
    return {"failed": failed, "tail": tail, "code": proc.returncode, "verified": verified_tests(report)}


# --------------------------------------------------------------------------- #
# Report.
# --------------------------------------------------------------------------- #
def _bullets(items, limit: int = 25) -> list[str]:
    items = list(items)
    lines = [f"- {x}" for x in items[:limit]]
    if len(items) > limit:
        lines.append(f"- … {len(items) - limit} more")
    return lines


def render(ctx: dict) -> str:
    L = [f"# Algo gate: **{ctx['verdict']}**", "",
         f"Base `{ctx['base']}` (merge-base `{ctx['merge_base'][:8]}`) vs the working tree "
         f"of `{ctx['branch']}`. Mode: "
         + ("**confirmed algorithm change**" if ctx["confirmed"] else "detection") + ".", ""]
    L += [f"> {r}" for r in ctx["reasons"]] + [""]

    L += ["## 1. Static: files on the decision path", ""]
    if not ctx["static"]:
        L.append("No changed file is on the decision path.")
    for f in ctx["static"]:
        flag = " ⚠️ **sensitive: " + ", ".join(f["sensitive"]) + "**" if f["sensitive"] else ""
        fns = ", ".join(f["functions"]) or "(no top-level code change)"
        moved = f" (moved from `{f['moved_from']}`)" if f.get("moved_from") else ""
        L.append(f"- `{f['path']}`{moved} [{f['area']}]: {fns}{flag}")
    L.append("")
    L += ["### Setups added or removed", ""]
    L += _bullets(ctx.get("setups") or []) or ["None: the same setups and variants on both sides."]
    L.append("")

    cmp_ = ctx["compare"]
    L += ["## 2. Behavioral: base vs change on frozen data", "",
          "| Probe | Compared | Changed | Decision flips |", "|---|---|---|---|"]
    labels = {"plans": "Swing plans + swing bots (20 tickers × 5 points × 2 paces)",
              "bot_rules": "Live `_BOTS` rule table (every kind/go/actionable/extended × score 0–100)",
              "replay": "Replay intraday bars (Gap-and-Go, reversals, swing)",
              "backtest": "Outcome-selected stress points (`backtest.py`)"}
    for name, sec in cmp_["sections"].items():
        flips = ", ".join(f"{k} {v}" for k, v in sec["flips"].items()) or "none"
        L.append(f"| {labels[name]} | {sec['total']} | {len(sec['changed'])} | {flips} |")
    L.append("")
    if cmp_["errors"]:
        L += ["Probe errors (counted as differences):", ""]
        L += _bullets(f"`{k}`: {v}" for k, v in cmp_["errors"].items()) + [""]
    for name, sec in cmp_["sections"].items():
        if sec["changed"]:
            L += [f"<details><summary>{name}: {len(sec['changed'])} changed</summary>", ""]
            L += _bullets(f"`{k}`: " + "; ".join(v[:4]) for k, v in sec["changed"].items())
            L += ["", "</details>", ""]

    s = cmp_["summary"]
    if s.get("base") or s.get("change"):
        L += ["### Backtest headline", "", "| Metric | Base | Change |", "|---|---|---|"]
        for k in (s.get("base") or s.get("change")):
            L.append(f"| {k} | {(s.get('base') or {}).get(k)} | {(s.get('change') or {}).get(k)} |")
        L.append("")

    if ctx.get("pytest"):
        pb, ph = ctx["pytest"]["base"], ctx["pytest"]["change"]
        L += ["## 3. Full test suite: base vs change", "",
              f"- Base: {pb['tail']}", f"- Change: {ph['tail']}"]
        new = sorted(set(ph["failed"]) - set(pb["failed"]))
        L += ["- New failures:"] + (_bullets(f"`{t}`" for t in new) if new else ["  none"])
        pre = sorted(set(ph["failed"]) & set(pb["failed"]))
        if pre:
            L.append(f"- Already failing on base (ignored): {', '.join(f'`{t}`' for t in pre)}")
        L.append("")

    if ctx.get("judged"):
        L += ["## What this change claims", "",
              f"Claim: **{ctx['claim'] or 'none given'}**. Correctness and profit are judged apart.", ""]
        for name, title in (("correctness", "Execution correctness"), ("economics", "Economic improvement")):
            found = ctx["judged"][name]
            if name == "economics" and ctx["claim"] != "improvement":
                L.append(f"- {title}: not claimed, so not judged and not approved.")
            else:
                L.append(f"- {title}: " + ("shown." if not found else f"{len(found)} open point(s), listed above."))
        L += ["", *_bullets(ctx["notes"], 40), ""]

    if ctx.get("history"):
        body = ctx["history"]["report"].replace("\n## ", "\n#### ").replace("# Replay A/B:", "Verdict:", 1)
        L += ["## 4. Real-history A/B: non-swing bots and setups", "", body, ""]

    L += ["## Not covered", "",
          "- Network backtests (`daytrade_backtest.py`, `backtest.py` live fetch): their "
          "offline equivalents above run on frozen data, so base and change see identical inputs.",
          "- Timing-dependent live behavior (stream ticks, worker interleaving): flagged "
          "statically through the sensitive execution functions, not simulated.",
          "- Sample size: ~200 frozen points. A metric move is a signal to review, not proof "
          "(see the statistical discipline in `CLAUDE.md`)."]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
# Layer 4 — real-history A/B (non-swing bots + every setup).
# --------------------------------------------------------------------------- #
ROWS = "history-rows.json"      # the replayed trades behind ``history.json``


def judged_days(evidence: dict, today: str) -> list[str]:
    """The replay options that keep a claimed improvement to its own sessions, up to yesterday.
    Before the first of them the replay runs on known data, and ``judge`` says so."""
    from datetime import timedelta
    first, last = evidence.get("first_session"), evidence.get("last_session")
    if evidence.get("claim") != "improvement" or not first or not last:
        return []
    end = min(last, (date.fromisoformat(today) - timedelta(days=1)).isoformat())
    return ["--from", first, "--to", end] if first <= end else []


def run_history(root: Path, merge_base: str, mode: str, scratch: Path, all_days=False, owner=None, monthly_data=None,
                days=()) -> dict:
    """Run ``algo_replay_ab.py`` (base = merge-base, change = this working tree)."""
    out = scratch / "history.json"
    script = Path(__file__).resolve().with_name("algo_replay_ab.py")
    proc = subprocess.run([sys.executable, str(script), "--base", merge_base, "--mode", mode,
                           "--json", str(out), "--rows", str(scratch / ROWS), *days]
                          + (["--all-days"] if all_days else [])
                          + (["--owner", owner] if owner else [])
                          + (["--monthly-data-usd", str(monthly_data)] if monthly_data is not None else []),
                          cwd=root, capture_output=True, text=True,
                          encoding="utf-8")
    if proc.returncode not in (0, 1, 3) or not out.exists():
        raise RuntimeError(f"invalid history, see coverage and parity: "
                           f"{proc.stderr[-1000:]} {proc.stdout[-1200:]}")
    result = json.loads(out.read_text(encoding="utf-8"))
    if result.get("errors") != 0 or result.get("verdict") != proc.returncode:
        raise RuntimeError("history errors or inconsistent verdict")
    return result


def run_account(root: Path, scratch: Path) -> Path:
    """``account_check.py`` on the rows of ``run_history``. The file it writes, there or not:
    ``algo_evidence.read_account`` holds the claim when it is missing or says anything else."""
    out = scratch / "account.json"
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve().with_name("account_check.py")),
                           str(scratch / ROWS), "--evidence", str(out)],
                          cwd=root, capture_output=True, text=True, encoding="utf-8")
    if not out.exists():
        print(f"[algo-gate] account check failed: {proc.stderr[-1200:]}", file=sys.stderr)
    return out


def with_drift(scratch: Path, parity: dict) -> dict:
    """The economics of ``run_history`` again, with each trade as far off as worker and replay were
    seen to be (``algo_evidence.with_drift``)."""
    linked = json.loads((scratch / ROWS).read_text(encoding="utf-8"))["linked"]
    sides = [{(r["ticker"], r["day"]): r for r in linked[side]} for side in ("base", "change")]
    return economics.evidence(*proof.with_drift(*sides, parity))


def edited_variants(static, root) -> set[str]:
    """The strategies whose own setup file was edited."""
    out = set()
    for item in static:
        if (item["functions"] or item["sensitive"]) and _is_setup(item["path"]) and (root / item["path"]).exists():
            out.update(_variants((root / item["path"]).read_text(encoding="utf8")))
    return out


# Real-money and account code that no replay of the paper bots reaches.
UNREPLAYED = ("stockanalyzer/portfoliobots/", "stockanalyzer/brokers/",
              "stockanalyzer/db/repositories/broker_ledger.py",
              "stockanalyzer/db/repositories/portfolio_bots.py")


def read_evidence(path: str | None) -> dict:
    """The claim of a change, written before its result is read (``docs/algo-gate.md``)."""
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("claim") not in ("correction", "improvement"):
        raise ValueError("evidence: claim must be correction or improvement")
    if data["claim"] == "improvement":
        family, effect = data.get("family"), data.get("effect_usd")
        minimum = data.get("min_changed", 30)
        if (not isinstance(family, list) or not family
                or any(not isinstance(b, str) or not b.strip() or b.strip() != b for b in family)
                or len(set(family)) != len(family)
                or type(effect) not in (int, float) or not math.isfinite(effect) or effect <= 0
                or type(minimum) is not int or minimum < 1):
            raise ValueError("evidence: require distinct strategies, positive effect_usd and positive min_changed")
        if data.get("universe") not in economics.MODES:
            raise ValueError("evidence: an improvement names the universe it is judged on, one of "
                             + ", ".join(sorted(economics.MODES)))
        try:
            date.fromisoformat(data.get("registered"))
        except (TypeError, ValueError) as exc:
            raise ValueError("evidence: an improvement needs a valid registration date") from exc
        ends = [data[k] for k in ("first_session", "last_session") if data.get(k) is not None]
        try:                                 # without them the claim is held, see ``chronology``
            in_order = [date.fromisoformat(x).isoformat() for x in ends] == ends == sorted(ends)
        except (TypeError, ValueError):
            in_order = False
        if not in_order:
            raise ValueError("evidence: first_session and last_session are dates, in that order")
    for field, kind in (("because", dict), ("tests", dict), ("family", list), ("remeasured", dict)):
        if not isinstance(data.get(field, kind()), kind):
            raise ValueError(f"evidence: {field} must be a {kind.__name__}")
    # One entry may speak for several things: "bot-a, bot-b": ...
    for field in ("because", "tests"):
        data[field] = {name.strip(): v for names, v in data.get(field, {}).items() for name in names.split(",")}
    return data


def has_dollars(shared) -> bool:
    """Does the replay's shared account give finite dollars for both sides, and for the finished
    bars where it lists them? A NaN is neither above nor below anything, so it would look like no fall."""
    try:
        return all(math.isfinite(view[k]) for side in ("base", "change")
                   for view in (shared[side], shared[side].get("finished_bars", shared[side]))
                   for k in ("net_usd", "drawdown"))
    except (KeyError, TypeError, AttributeError):
        return False


def judge(*, evidence: dict, static: list[dict], history: dict | None, algo_change: bool, behavior: bool,
          edited: set[str], worse: list[str], failed: list[str], known_tests: set[str],
          verified: set[str] | None = None, on_base: dict[str, str] | None = None,
          parity: dict | None = None, timing: tuple[list[str], list[str]] | None = None,
          ran=None, account: dict | None = None, drifted: dict | None = None) -> tuple[dict, list[str]]:
    """({"correctness": problems, "economics": problems}, notes) of a confirmed change.
    ``on_base``: ``prove_on_base``. ``ran``: ``algo_evidence.not_run`` of this comparison.
    ``parity``: ``algo_evidence.read_parity``. ``timing``: ``algo_evidence.chronology``.
    ``account``: ``algo_evidence.read_account``. ``drifted``: ``with_drift``. Only an improvement
    needs the last four, and without one of them it is held.

    Two questions with different answers. Correctness: is what moved explained, pinned by a
    test, and seen on every usable day? A correction may well lower historical profit and
    still be right, so its results are reported and hold nothing. Economics: is a claimed
    improvement shown? Only for the strategies the claim names. A strategy that did not move
    is no evidence either way, and neither is one nobody trades."""
    because, tests = evidence.get("because", {}), evidence.get("tests", {})
    correctness, economic, notes = [], [], []
    touched = proof.changed_names(static)
    needs = {}                                  # what must be explained -> how it moved
    if history:
        if algo_change and not history.get("all_days"):
            correctness.append("Selected history cannot clear a changed algorithm. Use full history and all days.")
        for bot in history["changed_bots"]:
            x = history["economics"].get(bot, {})
            needs[bot] = f"trades changed, {x.get('delta_usd', 0.0):+.2f} $ on {x.get('changed', 0)} dates"
            if x.get("uncosted"):
                correctness.append(f"{bot}: {x['uncosted']} rows could not be costed.")
        for bot in sorted(edited - set(history["changed_bots"])):
            if not history["economics"].get(bot, {}).get("trades"):
                needs[bot] = "edited, no fills in the history"
        if history.get("signal_only"):
            needs["signals"] = f"signals changed without a trade on {history['signal_only']} days"
        quiet = sorted(set(history.get("unobserved", [])) - set(needs))
        if quiet:
            notes.append("No fills on either side, so nothing to judge: " + ", ".join(quiet) + ".")
    elif algo_change:
        correctness.append("No real-history replay was run.")
    if worse:
        needs["backtest"] = "frozen metrics fell: " + "; ".join(worse)
    elif behavior:
        needs["frozen data"] = "decisions on frozen data changed"
    for folder in UNREPLAYED:
        if any(f["path"].startswith(folder) and (f["functions"] or f["sensitive"]) for f in static):
            needs[folder] = "edited, and no replay reaches it"
    for item in static:
        if item["area"] == "execution" and item["sensitive"]:
            needs[item["path"]] = "live wiring edited, which the replay doesn't run"
    for name, how in needs.items():
        if not because.get(name):
            correctness.append(f"Not explained in the evidence file: {name} ({how}).")
        pinned = tests.get(name) or []
        if not pinned:
            correctness.append(f"No test named for {name} in the evidence file.")
        for entry in pinned:
            test = proof.cited(entry)
            if test not in known_tests:
                correctness.append(f"{name}: the named test {test} does not exist.")
            elif any(f == test or f.startswith((test + "::", test + "[")) for f in failed):
                correctness.append(f"{name}: the named test {test} fails.")
            elif verified is not None and test not in verified:
                correctness.append(f"{name}: no complete passing run for {test}. Check skips or name a passing test.")
            elif why := proof.uncovered(entry, touched, on_base or {}, ran):
                correctness.append(f"{name}: {test} {why}.")
            else:
                there = ", fails on the base" if entry["kind"] == "regression" else ""
                notes.append(f"{name}: {test} ({entry['kind']}{there}) runs the change in {', '.join(entry['covers'])}. "
                             f"{entry['why']}")
    results = []
    if history:
        notes += [f"{bot}, uncertain: {x['fills']} purchases below the bar's open, {x['stops']} stops whose bar "
                  f"traded lower, {x['missing']} trades without bars, at worst {x['usd']:+.2f} $."
                  for bot, x in sorted(history.get("doubts", {}).items()) if bot in history["changed_bots"]]
    if history:
        results += [f"Regression rule: {x}" for x in history.get("regressions", [])]
        results += [f"Drop that hangs on exceptional days: {x}" for x in history.get("noise", [])]
        # The replay's own account. Never call it ``account``: that is the independent check of it.
        shared = history.get("account")
        if shared and not has_dollars(shared):
            correctness.append("Unusable shared account results: a side or a dollar figure is missing or not a number.")
        elif shared:
            old, new = shared["base"], shared["change"]
            if "finished_bars" in old and "finished_bars" in new:
                notes.append(f"All bots, diagnostic only (includes forming bars) {old['net_usd']:+.2f} "
                             f"→ {new['net_usd']:+.2f} $. The shared account check uses finished bars.")
                old, new = old["finished_bars"], new["finished_bars"]
            elif evidence.get("claim") == "improvement":
                economic.append("Missing finished-bar account comparison.")
            line = (f"Shared account: net {old['net_usd']:+.2f} → {new['net_usd']:+.2f} $, "
                    f"drawdown {old['drawdown']:.2f} → {new['drawdown']:.2f} $")
            fell = new["net_usd"] < old["net_usd"] - .005 or new["drawdown"] > old["drawdown"] + .005
            (results if fell else notes).append(line)
        elif algo_change:
            correctness.append("Missing shared account results.")
    claim = evidence.get("claim")
    if claim == "improvement":
        late, dated = timing or (["Nobody checked that the rule came before its data."], [])
        economic += late
        notes += dated
        if history:
            late, dated = proof.window(evidence, history)
            economic += late
            notes += dated
            mode = history.get("ctx", {}).get("mode")
            if mode != evidence.get("universe") or not history.get("all_days"):
                economic.append(f"An improvement is judged on all days of the universe it named beforehand "
                                f"({evidence.get('universe')}). This ran {mode}"
                                + ("." if history.get("all_days") else " on selected days."))
            unproven = {bot: proof.unproven(bot, parity, evidence.get("universe")) for bot in evidence["family"]}
            economic += [f"{bot}: {why}." for bot, why in unproven.items() if why]
            if shifted := proof.other_window(parity, evidence):
                economic.append(shifted)
            bar = evidence["family"], evidence["effect_usd"], evidence.get("min_changed", 30)
            shown = economics.promotion(history["economics"], *bar)
            economic += [f"{bot}: {why}." for bot, why in shown.items() if why]
            if "cautious" in history:
                worst = economics.promotion(history["cautious"], *bar)
                economic += [f"{bot}: uncertain. The gain needs fills or stop prices nobody saw. Without them: "
                             f"{worst[bot]}." for bot, why in shown.items() if not why and worst[bot]]
            else:
                economic.append("Fills inside a bar and stop gaps were not counted.")
            # Trades that count as the same still differ in dollars. A small gain may be only that.
            compared = [bot for bot, why in unproven.items() if not why]
            if compared and drifted is None:
                economic.append("Nobody asked whether the dollars between worker and replay could make up the gain.")
            elif compared:
                worst = economics.promotion(drifted, *bar)
                notes += [f"{bot}: {proof.drift_note(bot, parity)}." for bot in compared]
                economic += [f"{bot}: uncertain. What worker and replay were seen to differ by could overturn the gain. "
                             f"With it: {worst[bot]}." for bot in compared if not shown[bot] and worst[bot]]
            if account is None:
                economic.append("Nobody held the shared account against the router and an account worked out by hand.")
            elif not isinstance(account, dict) or not all(
                    isinstance(account.get(k), list) for k in ("problems", "notes", "bots")):
                economic.append("The account check can't be read, so it shows nothing.")
            else:
                economic += account["problems"] or [
                    f"{bot}: the account check saw no order of it." for bot in evidence["family"]
                    if bot not in account["bots"] and not bot.startswith(economics.FORMING_BAR_BOTS)]
                notes += account["notes"]
            economic += [f"{bot}: worse than before (paired interval below zero)." for bot in history["changed_bots"]
                         if bot not in shown and history["economics"].get(bot, {}).get("change") == "negative"]
        else:
            economic.append("An improvement needs a real-history replay.")
        economic += results
    else:
        notes += results
    if algo_change and not needs:
        notes.append("Nothing moved: the same trades on every replayed day and the same frozen decisions.")
    if not claim and (needs or algo_change):
        correctness.append("No claim. Say in an evidence file whether this is a correction or an "
                           "improvement (`--evidence`, docs/algo-gate.md).")
    return {"correctness": correctness, "economics": economic}, notes


def history_moves(history: dict) -> list[str]:
    """Bots/setups that exist on the base and whose real-history trades changed."""
    base_bots = (history.get("bots") or [{}])[0]
    return sorted(b for b in history.get("changed_bots") or [] if b in base_bots)


BASE_REFS = ("origin/devel", "origin/dev", "origin/master")   # devel is where work merges


def test_names(root: Path) -> set[str]:
    """Every test file, and every ``file::test`` in it."""
    out = set()
    for path in (root / "tests").glob("test_*.py"):
        name = f"tests/{path.name}"
        out.add(name)
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
                out.add(f"{name}::{node.name}")
    return out


def default_base(refs: list[str]) -> str:
    """The first of ``BASE_REFS`` this clone has; the last one when it has none."""
    return next((r for r in BASE_REFS if r in refs), BASE_REFS[-1])


# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=None, help="base ref (default: the first of " + ", ".join(BASE_REFS) + ")")
    ap.add_argument("--confirmed-algo-change", action="store_true",
                    help="ONLY after the user explicitly confirmed this change is meant to "
                         "alter the algorithm: run the full verification")
    ap.add_argument("--full-suite", action="store_true",
                    help="also run the full pytest suite on base and change (implied by "
                         "--confirmed-algo-change; does NOT confirm anything)")
    ap.add_argument("--evidence", help="JSON file with the claim of this change (docs/algo-gate.md)")
    ap.add_argument("--parity", help="file of live_parity.py simulate --evidence, for a claimed improvement")
    ap.add_argument("--report", help="also write the markdown report here")
    ap.add_argument("--monthly-data-usd", type=float, help="subscription per calendar month touched")
    ap.add_argument("--owner", help="use stored ETF links for this owner")
    ap.add_argument("--keep-json", help="directory to keep both probe JSON files and the account check")
    ap.add_argument("--all-days", action="store_true", help="replay every available day in history")
    ap.add_argument("--history", choices=tuple(economics.MODES),
                    help="also replay real history for the non-swing bots and every setup "
                         "(scripts/algo_replay_ab.py); confirmed mode runs `fast` by default")
    args = ap.parse_args()
    evidence = read_evidence(args.evidence)
    history_mode = args.history or ("fast" if args.confirmed_algo_change or args.all_days else None)

    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    base = args.base
    if base is None:
        refs = git("branch", "-r", "--format=%(refname:short)", cwd=root).split()
        base = default_base(refs)
    merge_base = git("merge-base", base, "HEAD", cwd=root)
    probe = Path(__file__).resolve().with_name("algo_probe.py")

    scratch = Path(tempfile.mkdtemp(prefix="algo-gate-"))
    base_tree = scratch / "base"
    git("worktree", "add", "--detach", str(base_tree), merge_base, cwd=root)
    try:
        print(f"[algo-gate] static scan vs {base} ({merge_base[:8]})", file=sys.stderr)
        static = static_scan(root, merge_base)
        print("[algo-gate] probing base …", file=sys.stderr)
        base_fp = run_probe(probe, base_tree, scratch / "base.json")
        print("[algo-gate] probing change …", file=sys.stderr)
        head_fp = run_probe(probe, root, scratch / "change.json")
        cmp_ = compare(base_fp, head_fp)
        if args.keep_json:
            keep = Path(args.keep_json)
            keep.mkdir(parents=True, exist_ok=True)
            shutil.copy(scratch / "base.json", keep / "probe_base.json")
            shutil.copy(scratch / "change.json", keep / "probe_change.json")

        behavior_changed = bool(cmp_["errors"]) or any(
            sec["changed"] for sec in cmp_["sections"].values())
        direct = [f for f in static if f["area"] in ("core", "inputs", "simulator") and f["functions"]]
        sensitive = [f for f in static if f["sensitive"]]
        setups = setup_changes(root, merge_base)
        algo_change = behavior_changed or bool(direct) or bool(sensitive) or bool(setups)

        reasons: list[str] = []
        if setups:
            reasons.append("The set of setups changed (adding, removing or renaming a setup "
                           "or variant is an algorithm change): " + "; ".join(setups) + ".")
        if direct:
            reasons.append("Direct edits to decision code or its inputs: "
                           + ", ".join(f"`{f['path']}`" for f in direct) + ".")
        if sensitive:
            reasons.append("Bot-execution functions changed: " + ", ".join(
                f"`{f['path']}`: {', '.join(f['sensitive'])}" for f in sensitive) + ".")
        if behavior_changed:
            n = sum(len(s["changed"]) for s in cmp_["sections"].values())
            reasons.append(f"Behavior differs from base on frozen data ({n} outputs changed"
                           + (", probe errors" if cmp_["errors"] else "") + ").")

        history = None
        if history_mode:
            print(f"[algo-gate] real-history A/B ({history_mode}) …", file=sys.stderr)
            history = run_history(root, merge_base, history_mode, scratch, args.all_days, args.owner,
                                  args.monthly_data_usd, judged_days(evidence, date.today().isoformat()))
            moved = history_moves(history)
            if history.get("signal_only") or history.get("added"):
                algo_change = True
                reasons.append("Signals or the set of traded variants changed.")
            if moved:
                algo_change = True
                reasons.append("Real-history trades differ for existing bots/setups: "
                               + ", ".join(f"`{b}`" for b in moved) + ".")
            if history.get("noise"):
                reasons.append("Real-history drop that does not survive the noise check "
                               "(review, not a regression): " + "; ".join(history["noise"]) + ".")
            for x in history.get("paired") or []:
                reasons.append(f"Added `{x['variant']}` vs `{x['control']}` on the same "
                               f"entries: Δ {x['delta']:+.2f} R over {x['pairs']} pairs / "
                               f"{x['dates']} dates (t {x['t']}, p {x['p']}): "
                               f"{x['reading']}.")

        ctx = {"base": base, "merge_base": merge_base, "branch": git("branch", "--show-current", cwd=root)
               or "detached", "confirmed": args.confirmed_algo_change, "static": static,
               "compare": cmp_, "reasons": reasons, "setups": setups, "history": history}

        new_fail: list[str] = []
        if args.full_suite or args.confirmed_algo_change:
            print("[algo-gate] full test suite on base and change …", file=sys.stderr)
            ctx["pytest"] = {"base": run_pytest(base_tree, scratch),
                             "change": run_pytest(root, scratch)}
            new_fail = sorted(set(ctx["pytest"]["change"]["failed"])
                              - set(ctx["pytest"]["base"]["failed"]))

        if not args.confirmed_algo_change:
            if algo_change:
                ctx["verdict"] = "BLOCKED: algorithm change detected"
                reasons.append("This needs the user's explicit confirmation that the change is "
                               "meant to alter the algorithm. Then rerun with "
                               "`--confirmed-algo-change` for the full no-regression check.")
            elif new_fail:
                ctx["verdict"] = "FAIL: new test failures"
                reasons.append(f"No algorithm change, but {len(new_fail)} test(s) fail that pass "
                               "on base.")
            else:
                ctx["verdict"] = "PASS: no algorithm change" + (
                    " (full suite verified)" if "pytest" in ctx else "")
                reasons.append("No decision-path edit, no sensitive execution change, and "
                               "identical decisions, bot verdicts and backtest outcomes"
                               + (", and no new test failures vs base." if "pytest" in ctx else "."))
        else:
            worse = metric_regressions(cmp_["summary"])
            learn = "algolab/LEARNINGS.md" in git("diff", "--name-only", merge_base, cwd=root).split()
            broken = []
            if new_fail:
                broken.append(f"{len(new_fail)} new test failure(s).")
            if algo_change and not learn:
                broken.append("No dated `algolab/LEARNINGS.md` entry (required by CLAUDE.md).")
            if cmp_["errors"]:
                broken.append("The probe errored on one side; behavior could not be compared.")
            improves = evidence.get("claim") == "improvement"
            parity = proof.read_parity(args.parity, root) if args.parity and improves else None
            account = None
            if improves and history:
                print("[algo-gate] account check …", file=sys.stderr)
                file = run_account(root, scratch)
                account = proof.read_account(file, history, root)
                if args.keep_json and file.exists():
                    shutil.copy(file, Path(args.keep_json) / "account.json")
            print("[algo-gate] what the named tests run …", file=sys.stderr)
            found, notes = judge(
                on_base=prove_on_base(base_tree, root, evidence, scratch),
                ran=partial(proof.not_run, root, proof.changed_lines(root, merge_base, static),
                            trace_tests(root, evidence, scratch)),
                parity=parity, account=account,
                drifted=with_drift(scratch, parity) if parity and not parity["problems"] and history else None,
                timing=proof.chronology(args.evidence, evidence, root) if improves else None,
                evidence=evidence, static=static, history=history, algo_change=algo_change,
                behavior=behavior_changed, edited=edited_variants(static, root), worse=worse,
                failed=ctx["pytest"]["change"]["failed"], known_tests=test_names(root),
                verified=set(ctx["pytest"]["change"]["verified"]))
            ctx["judged"], ctx["claim"], ctx["notes"] = found, evidence.get("claim"), notes
            if broken:
                ctx["verdict"] = "FAIL: test, probe or audit requirements"
            elif not algo_change:
                ctx["verdict"] = "PASS: no algorithm change (full suite verified)"
                reasons.append("No algorithm change was detected, and the full suite has no new "
                               "failures vs base.")
            elif found["correctness"]:
                ctx["verdict"] = "HOLD: correctness not shown"
            elif found["economics"]:
                ctx["verdict"] = "HOLD: improvement not shown"
            elif evidence["claim"] == "correction":
                ctx["verdict"] = "PASS: execution correctness only, no profitability approval"
            else:
                ctx["verdict"] = "PASS: improvement shown on this history, ready for review"
            reasons += broken + found["correctness"] + found["economics"]
            if evidence.get("claim") == "correction":
                reasons += [f"Cost of the correction, for your decision: {x}" for x in notes
                            if x.startswith(("Regression rule", "Drop that", "Shared account"))]

        report = render(ctx)
        sys.stdout.buffer.write(report.encode("utf-8"))
        if args.report:
            Path(args.report).write_text(report, encoding="utf-8")
        return 0 if ctx["verdict"].startswith("PASS") else 1
    except Exception as exc:                                  # surface, don't hide
        print(f"[algo-gate] ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(base_tree)], cwd=root,
                       capture_output=True)
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
