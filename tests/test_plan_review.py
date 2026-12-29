"""The plan-review loop (.claude/skills/plan-review): the ledger, the stop rule and one
whole loop against a fake Codex. No network and no real Codex."""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "plan-review"
_spec = importlib.util.spec_from_file_location("plan_review", SKILL / "scripts" / "plan_review.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

CATALOG = [
    {"slug": "gpt-9-sol", "visibility": "list", "priority": 1},
    {"slug": "gpt-8-astra", "visibility": "list", "priority": 6},
    {"slug": "gpt-9-astra", "visibility": "list", "priority": 2},
    {"slug": "gpt-10-astra", "visibility": "hide", "priority": 0},
]


def _finding(severity="major", title="t"):
    return {"severity": severity, "title": title, "section": "Change", "problem": "p",
            "evidence": "app.py:1", "suggestion": "s"}


def _reply(findings=(), previous=()):
    return {"summary": "sum", "checked": ["app.py"], "previous": list(previous),
            "findings": list(findings)}


def _prev(fid, status):
    return {"id": fid, "status": status, "note": "n"}


def _ledger(*findings):
    ledger = {"rounds": [], "findings": []}
    pr.apply_round(ledger, _reply(findings), {"plan_hash": "h1"})
    return ledger


# --- stop rule ---

def test_only_blocker_and_major_findings_keep_the_loop_going():
    assert pr.result(_ledger(_finding("blocker")), 5)[0] == "REVISE"
    assert pr.result(_ledger(_finding("major")), 5)[0] == "REVISE"
    assert pr.result(_ledger(_finding("minor")), 5)[0] == "CONVERGED"
    assert pr.result(_ledger(), 5)[0] == "CONVERGED"


def test_an_unreviewed_plan_has_not_converged():
    assert pr.result({"rounds": [], "findings": []}, 5)[0] == "REVISE"


def test_a_finding_codex_does_not_mention_stays_open():
    ledger = _ledger(_finding())
    pr.respond(ledger, "F1", "fixed", "done")
    pr.apply_round(ledger, _reply(), {"plan_hash": "h2"})
    assert ledger["findings"][0]["status"] == "open"
    assert pr.result(ledger, 5)[0] == "REVISE"


@pytest.mark.parametrize("status", ["resolved", "withdrawn"])
def test_codex_closes_a_finding(status):
    ledger = _ledger(_finding())
    pr.respond(ledger, "f1", "rejected", "app.py:9 shows otherwise")
    pr.apply_round(ledger, _reply(previous=[_prev("F1", status)]), {"plan_hash": "h1"})
    assert pr.result(ledger, 5)[0] == "CONVERGED"
    with pytest.raises(pr.ReviewError, match="already"):
        pr.respond(ledger, "F1", "fixed", "again")


def test_a_finding_rejected_twice_and_still_held_goes_to_the_user():
    ledger = _ledger(_finding())
    for expected in ("REVISE", "ESCALATE"):
        pr.respond(ledger, "F1", "rejected", "no")
        pr.apply_round(ledger, _reply(previous=[_prev("F1", "open")]), {"plan_hash": "h1"})
        assert pr.result(ledger, 5)[0] == expected


def test_the_round_limit_escalates():
    assert pr.result(_ledger(_finding()), 1)[0] == "ESCALATE"


# --- guards before a round ---

def test_a_round_needs_every_finding_answered_and_a_changed_plan():
    ledger = _ledger(_finding(), _finding("minor"))
    pr.respond(ledger, "F1", "fixed", "done")
    with pytest.raises(pr.ReviewError, match="F2"):
        pr.check_ready(ledger, "h2", 5)
    pr.respond(ledger, "F2", "rejected", "why")
    with pytest.raises(pr.ReviewError, match="has not changed"):
        pr.check_ready(ledger, "h1", 5)
    with pytest.raises(pr.ReviewError, match="round limit"):
        pr.check_ready(ledger, "h2", 1)
    pr.check_ready(ledger, "h2", 5)


def test_an_answer_needs_a_reason():
    with pytest.raises(pr.ReviewError, match="empty"):
        pr.respond(_ledger(_finding()), "F1", "rejected", "  ")


# --- model, reply, prompt ---

def test_the_model_family_resolves_to_the_best_ranked_listed_model():
    assert pr.pick_model(CATALOG, "astra") == "gpt-9-astra"
    assert pr.pick_model(CATALOG, "gpt-8-astra") == "gpt-8-astra"
    with pytest.raises(pr.ReviewError, match="gpt-9-sol"):
        pr.pick_model(CATALOG, "nova")


@pytest.mark.parametrize("text", [
    "looks good to me", "[]", json.dumps({"summary": "s"}),
    json.dumps(_reply([_finding("critical")])), json.dumps(_reply(previous=[_prev("F1", "ok")])),
])
def test_a_malformed_reply_never_counts_as_approval(text):
    with pytest.raises(pr.ReviewError):
        pr.parse_reply(text)


def test_the_schema_is_strict_and_matches_the_script():
    schema = json.loads(pr.SCHEMA.read_text(encoding="utf-8"))

    def walk(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for child in [*node.get("properties", {}).values(), *([node["items"]] if "items" in node else [])]:
            walk(child)

    walk(schema)
    severity = schema["properties"]["findings"]["items"]["properties"]["severity"]
    assert tuple(severity["enum"]) == pr.SEVERITIES


def test_the_prompt_carries_the_plan_and_the_answers_without_expanding_plan_text():
    ledger = _ledger(_finding(title="stop is ambiguous"))
    pr.respond(ledger, "F1", "rejected", "defined in section 2")
    prompt = pr.build_prompt("docs/plans/x.md", "my plan {{LEDGER}}", ledger, 5)
    assert "Round: 2 of at most 5" in prompt
    assert "stop is ambiguous" in prompt and "rejected: defined in section 2" in prompt
    assert "my plan {{LEDGER}}" in prompt


# --- a whole loop with a fake Codex ---

FAKE = '''
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
if args[:2] == ["login", "status"]:
    sys.exit(0 if (here / "signed_in").exists() else 1)
if args[:2] == ["debug", "models"]:
    print((here / "catalog.json").read_text()); sys.exit(0)
(here / "args.json").write_text(json.dumps(args))
(here / "prompt.txt").write_text(sys.stdin.read())
reply = here / "reply.json"
if (here / "hang").exists():
    time.sleep(60)
if not reply.exists():
    print("boom: quota"); sys.exit(1)
Path(args[args.index("--output-last-message") + 1]).write_text(reply.read_text())
'''


@pytest.fixture
def fake(tmp_path):
    """A repository with a plan, and a `codex` that answers with whatever reply.json holds."""
    bin_dir, repo = tmp_path / "bin", tmp_path / "repo"
    bin_dir.mkdir()
    (repo / "docs").mkdir(parents=True)
    (bin_dir / "fake.py").write_text(FAKE)
    (bin_dir / "catalog.json").write_text(json.dumps({"models": CATALOG}))
    (bin_dir / "signed_in").touch()
    if os.name == "nt":
        exe = bin_dir / "codex.cmd"
        exe.write_text(f'@"{sys.executable}" "{bin_dir / "fake.py"}" %*\n')
    else:
        exe = bin_dir / "codex"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "fake.py"}" "$@"\n')
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".gitignore").write_text(".local/\n")
    plan = repo / "docs" / "plan.md"
    plan.write_text("# Plan v1\n")

    def run(command, *rest):
        extra = ["--codex", str(exe)] if command == "review" else []
        return pr.main([command, str(plan), *rest, *extra])

    def answer(reply):
        (bin_dir / "reply.json").write_text(json.dumps(reply))

    return run, answer, plan, bin_dir


def test_a_loop_from_first_finding_to_convergence(fake, capsys):
    run, answer, plan, bin_dir = fake
    answer(_reply([_finding("minor", "small"), _finding("blocker", "no stop")]))
    assert run("review") == 0
    out = capsys.readouterr().out
    assert out.strip().endswith("RESULT: REVISE")
    assert "F1 [blocker] no stop" in out                    # most severe first
    assert "WARNING" not in out                             # its own files are not "changes"

    args = json.loads((bin_dir / "args.json").read_text())
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert args[args.index("-c") + 1] == "approval_policy=never"  # no way out of the sandbox
    assert "--ignore-rules" in args
    assert args[args.index("--model") + 1] == "gpt-9-astra"

    assert run("review") == 2                               # nothing answered yet
    assert run("respond", "F1", "fixed", "added a stop") == 0
    assert run("respond", "F2", "rejected", "out of scope") == 0
    assert run("review") == 2                               # "fixed", but the plan is the same
    plan.write_text("# Plan v2, with a stop\n")
    answer(_reply(previous=[_prev("F1", "resolved"), _prev("F2", "withdrawn")]))
    capsys.readouterr()
    assert run("review") == 0
    assert capsys.readouterr().out.strip().endswith("RESULT: CONVERGED")
    prompt = (bin_dir / "prompt.txt").read_text()
    assert "Plan v2" in prompt and "fixed: added a stop" in prompt


def test_a_failed_run_records_no_round(fake, capsys):
    run, _, _, bin_dir = fake
    assert run("review") == 2
    assert "boom: quota" in capsys.readouterr().err
    (bin_dir / "signed_in").unlink()
    assert run("review") == 2
    assert "codex login" in capsys.readouterr().err
    assert run("status") == 0
    assert "Rounds: 0" in capsys.readouterr().out


def test_a_hanging_codex_is_stopped(fake, capsys):
    run, _, _, bin_dir = fake
    (bin_dir / "hang").touch()
    started = time.monotonic()
    assert run("review", "--timeout-min", "0.03") == 2
    assert "did not finish" in capsys.readouterr().err
    assert time.monotonic() - started < 30


def test_a_missing_codex_is_reported(fake, capsys):
    plan = fake[2]
    assert pr.main(["review", str(plan), "--codex", "no-such-codex"]) == 2
    assert "npm install -g @openai/codex" in capsys.readouterr().err
