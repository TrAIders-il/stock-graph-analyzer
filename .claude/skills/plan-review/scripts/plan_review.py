"""One round of the plan-review loop: Codex reviews a plan, the ledger decides what is next.

    python plan_review.py check
    python plan_review.py review  docs/plans/x.md
    python plan_review.py respond docs/plans/x.md F1 fixed|rejected "note"
    python plan_review.py status  docs/plans/x.md

The last line of `review` and `status` is `RESULT: REVISE | CONVERGED | ESCALATE`.
Standard library only. State lives in .local/plan-review/<plan name>/ (git-ignored).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
SCHEMA = SKILL / "findings.schema.json"
TEMPLATE = SKILL / "reviewer.md"
SEVERITIES = ("blocker", "major", "minor")
BLOCKING = ("blocker", "major")
MAX_REJECTIONS = 2  # rejected this often and still held by Codex: a person decides


class ReviewError(Exception):
    """Something the caller has to fix before a round can run."""


# --- ledger ---------------------------------------------------------------------------

def open_findings(ledger: dict) -> list[dict]:
    return [f for f in ledger["findings"] if f["status"] == "open"]


def unanswered(ledger: dict) -> list[dict]:
    return [f for f in open_findings(ledger) if not f["answer"]]


def respond(ledger: dict, finding_id: str, action: str, note: str) -> dict:
    finding = next((f for f in ledger["findings"] if f["id"].lower() == finding_id.lower()), None)
    if finding is None:
        raise ReviewError(f"no finding {finding_id} in the ledger")
    if finding["status"] != "open":
        raise ReviewError(f"{finding['id']} is already {finding['status']}")
    if not note.strip():
        raise ReviewError("the note is empty: say what changed, or why the finding is wrong")
    finding["answer"] = {"action": action, "note": note.strip()}
    return finding


def check_ready(ledger: dict, plan_hash: str, max_rounds: int) -> None:
    """Refuse a round that could not tell Codex anything new."""
    if not ledger["rounds"]:
        return
    missing = unanswered(ledger)
    if missing:
        raise ReviewError("answer these first (respond ... fixed|rejected): "
                          + ", ".join(f["id"] for f in missing))
    fixed = [f["id"] for f in open_findings(ledger) if f["answer"]["action"] == "fixed"]
    if fixed and ledger["rounds"][-1]["plan_hash"] == plan_hash:
        raise ReviewError(f"{', '.join(fixed)} marked fixed, but the plan has not changed "
                          "since the last round")
    if len(ledger["rounds"]) >= max_rounds:
        raise ReviewError(f"round limit reached ({max_rounds}): take it to the user, or raise "
                          "--max-rounds if they ask for more")


def apply_round(ledger: dict, reply: dict, meta: dict) -> None:
    """Record Codex's reply: verdicts on open findings first, then the new ones."""
    number = len(ledger["rounds"]) + 1
    verdicts = {p["id"].lower(): p for p in reply["previous"]}
    for finding in open_findings(ledger):
        verdict = verdicts.get(finding["id"].lower())
        # A finding Codex forgot to mention stays open: silence is not approval.
        status = verdict["status"] if verdict else "open"
        note = verdict["note"] if verdict else "(no verdict given this round)"
        finding["history"].append({"round": number, "answer": finding["answer"],
                                   "verdict": status, "note": note})
        finding["status"], finding["answer"] = status, None
    order = sorted(reply["findings"], key=lambda f: SEVERITIES.index(f["severity"]))
    for new in order:
        ledger["findings"].append({"id": f"F{len(ledger['findings']) + 1}", "round": number,
                                   **new, "status": "open", "answer": None, "history": []})
    ledger["rounds"].append({"n": number, "summary": reply["summary"],
                             "checked": reply["checked"], **meta})


def rejections(finding: dict) -> int:
    return sum(1 for h in finding["history"] if h["answer"] and h["answer"]["action"] == "rejected")


def result(ledger: dict, max_rounds: int) -> tuple[str, str]:
    if not ledger["rounds"]:
        return "REVISE", "no round has run yet"
    blocking = [f for f in open_findings(ledger) if f["severity"] in BLOCKING]
    if not blocking:
        minor = len(open_findings(ledger))
        return "CONVERGED", f"no blocker or major finding open, {minor} minor to settle"
    stuck = [f["id"] for f in blocking if rejections(f) >= MAX_REJECTIONS]
    if stuck:
        return "ESCALATE", f"Claude and Codex disagree on {', '.join(stuck)}"
    if len(ledger["rounds"]) >= max_rounds:
        return "ESCALATE", f"{len(blocking)} serious finding(s) open after {max_rounds} rounds"
    return "REVISE", f"{len(blocking)} serious finding(s) open"


def parse_reply(text: str) -> dict:
    """Codex enforces the schema; check it anyway, because the stop rule depends on it."""
    try:
        reply = json.loads(text)
    except ValueError as exc:
        raise ReviewError(f"Codex did not return JSON: {exc}") from exc
    ok = (isinstance(reply, dict)
          and isinstance(reply.get("summary"), str)
          and all(isinstance(reply.get(k), list) for k in ("checked", "previous", "findings"))
          and all(isinstance(p, dict) and isinstance(p.get("id"), str)
                  and isinstance(p.get("note"), str)
                  and p.get("status") in ("resolved", "withdrawn", "open")
                  for p in reply["previous"])
          and all(isinstance(f, dict) and f.get("severity") in SEVERITIES
                  and all(isinstance(f.get(k), str)
                          for k in ("title", "section", "problem", "evidence", "suggestion"))
                  for f in reply["findings"]))
    if not ok:
        raise ReviewError("Codex's reply does not match findings.schema.json")
    return reply


# --- prompt ---------------------------------------------------------------------------

def ledger_text(ledger: dict) -> str:
    if not ledger["findings"]:
        return "(first round: nothing yet)"
    lines = []
    for f in ledger["findings"]:
        if f["status"] != "open":
            lines.append(f"{f['id']} [{f['severity']}] {f['title']} -- closed: {f['status']}")
            continue
        lines += [f"{f['id']} [{f['severity']}] {f['title']} -- OPEN",
                  f"  section: {f['section']}", f"  problem: {f['problem']}",
                  f"  evidence: {f['evidence']}", f"  suggestion: {f['suggestion']}"]
        for h in f["history"]:
            said = f"{h['answer']['action']}: {h['answer']['note']}" if h["answer"] else "-"
            lines.append(f"  round {h['round']}: author {said} | you: {h['verdict']}, {h['note']}")
        if f["answer"]:
            lines.append(f"  author now: {f['answer']['action']}: {f['answer']['note']}")
    return "\n".join(lines)


def build_prompt(plan_path: str, plan: str, ledger: dict, max_rounds: int) -> str:
    # The plan goes in last, so a placeholder inside its text is never expanded.
    return (TEMPLATE.read_text(encoding="utf-8")
            .replace("{{ROUND}}", str(len(ledger["rounds"]) + 1))
            .replace("{{MAX_ROUNDS}}", str(max_rounds))
            .replace("{{PLAN_PATH}}", plan_path)
            .replace("{{LEDGER}}", ledger_text(ledger))
            .replace("{{PLAN}}", plan))


# --- codex ----------------------------------------------------------------------------

def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", **kw)


def find_codex(name: str) -> str:
    path = shutil.which(name)  # resolves codex.cmd on Windows
    if not path:
        raise ReviewError("Codex CLI not found. Install it with `npm install -g @openai/codex`, "
                          "then run `codex login`")
    return path


def pick_model(catalog: list[dict], wanted: str) -> str:
    """An exact slug wins; otherwise the best-ranked listed model of that family."""
    if any(m["slug"] == wanted for m in catalog):
        return wanted
    listed = [m for m in catalog if m.get("visibility") == "list"]
    family = [m for m in listed if wanted.lower() in m["slug"].lower().split("-")]
    if not family:
        raise ReviewError(f"no model matches '{wanted}'. Available: "
                          + ", ".join(m["slug"] for m in listed))
    return min(family, key=lambda m: m.get("priority", 999))["slug"]


def preflight(codex: str, wanted: str) -> str:
    if _run([codex, "login", "status"]).returncode != 0:
        raise ReviewError("Codex is not signed in. Run `codex login`")
    models = _run([codex, "debug", "models"])
    try:
        catalog = json.loads(models.stdout)["models"]
    except (ValueError, KeyError, TypeError):
        raise ReviewError("could not read `codex debug models`. Update Codex with "
                          "`codex update`") from None
    return pick_model(catalog, wanted)


def tree_state(root: Path) -> str:
    """Fingerprint of the working tree, to notice an edit made during the review."""
    parts = [_run(["git", *args], cwd=root).stdout
             for args in (("status", "--porcelain", "-uall"), ("diff", "HEAD"))]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def kill_tree(proc: subprocess.Popen) -> None:
    """`codex` is a launcher: killing it alone would leave the real process running."""
    if os.name == "nt":
        _run(["taskkill", "/F", "/T", "/PID", str(proc.pid)])
    else:
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def ask_codex(codex: str, model: str, effort: str, root: Path, prompt: str,
              out: Path, log: Path, timeout_min: float) -> dict:
    out.unlink(missing_ok=True)
    # Read-only has two ways out: an approved escalation, and an allow rule the user saved for
    # interactive work. "never" and --ignore-rules close both.
    cmd = [codex, "exec", "--sandbox", "read-only", "-c", "approval_policy=never",
           "--ignore-rules", "--ephemeral", "--color", "never",
           "--model", model, "--effort", effort, "--cd", str(root),
           "--output-schema", str(SCHEMA), "--output-last-message", str(out), "-"]
    # Output goes straight to the log: it can be followed live, and no pipe outlives a kill.
    with log.open("wb") as sink:
        proc = subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=sink,
                                stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
        try:
            proc.communicate(prompt.encode("utf-8"), timeout=timeout_min * 60)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            raise ReviewError(f"Codex did not finish in {timeout_min:g} minutes "
                              f"(--timeout-min). Log: {log}") from None
    text = out.read_text(encoding="utf-8") if out.exists() else ""
    if proc.returncode != 0 or not text.strip():
        said = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        raise ReviewError(f"Codex failed (exit {proc.returncode}). Log: {log}\n"
                          + "\n".join(said[-8:]))
    return parse_reply(text)


# --- commands -------------------------------------------------------------------------

def locate(plan_arg: str) -> tuple[Path, Path, Path]:
    plan = Path(plan_arg).resolve()
    if not plan.is_file() or not plan.read_text(encoding="utf-8").strip():
        raise ReviewError(f"no plan at {plan_arg}")
    top = _run(["git", "rev-parse", "--show-toplevel"], cwd=plan.parent)
    if top.returncode != 0:
        raise ReviewError("the plan is not inside a git repository")
    root = Path(top.stdout.strip()).resolve()
    return plan, root, root / ".local" / "plan-review" / plan.stem


def load(state: Path) -> dict:
    path = state / "ledger.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"rounds": [], "findings": []}


def save(state: Path, ledger: dict) -> None:
    state.mkdir(parents=True, exist_ok=True)
    (state / "ledger.json").write_text(json.dumps(ledger, indent=2, ensure_ascii=False),
                                       encoding="utf-8")


def show(ledger: dict, max_rounds: int) -> None:
    for f in open_findings(ledger):
        print(f"\n{f['id']} [{f['severity']}] {f['title']}\n  section:    {f['section']}\n"
              f"  problem:    {f['problem']}\n  evidence:   {f['evidence']}\n"
              f"  suggestion: {f['suggestion']}")
        if f["history"]:
            print(f"  Codex still holds it: {f['history'][-1]['note']}")
        if f["answer"]:
            print(f"  answered:   {f['answer']['action']}: {f['answer']['note']}")
    closed = [f for f in ledger["findings"] if f["status"] != "open"]
    if closed:
        print("\nClosed: " + ", ".join(f"{f['id']} {f['status']}" for f in closed))
    name, why = result(ledger, max_rounds)
    print(f"\nRounds: {len(ledger['rounds'])} of {max_rounds}. {why}.\nRESULT: {name}")


def cmd_review(args: argparse.Namespace) -> None:
    plan, root, state = locate(args.plan)
    ledger = load(state)
    text = plan.read_text(encoding="utf-8")
    plan_hash = hashlib.sha256(text.encode()).hexdigest()
    check_ready(ledger, plan_hash, args.max_rounds)
    codex = find_codex(args.codex)
    model = preflight(codex, args.model)
    number = len(ledger["rounds"]) + 1
    print(f"Round {number}: {model}, effort {args.effort}, read-only", flush=True)
    state.mkdir(parents=True, exist_ok=True)
    prompt = build_prompt(plan.relative_to(root).as_posix(), text, ledger, args.max_rounds)
    before = tree_state(root)
    reply = ask_codex(codex, model, args.effort, root, prompt, state / f"round-{number}.json",
                      state / f"round-{number}.log", args.timeout_min)
    apply_round(ledger, reply, {"model": model, "effort": args.effort, "plan_hash": plan_hash})
    save(state, ledger)
    if tree_state(root) != before:
        print("WARNING: files in the repository changed during the review. "
              "Run `git status` before going on.")
    print(f"\n{reply['summary']}\nChecked: {'; '.join(reply['checked']) or 'nothing listed'}")
    show(ledger, args.max_rounds)


def cmd_respond(args: argparse.Namespace) -> None:
    _, _, state = locate(args.plan)
    ledger = load(state)
    finding = respond(ledger, args.id, args.action, args.note)
    save(state, ledger)
    left = [f["id"] for f in unanswered(ledger)]
    print(f"{finding['id']} {args.action}. Still unanswered: {', '.join(left) or 'none'}")


def cmd_status(args: argparse.Namespace) -> None:
    _, _, state = locate(args.plan)
    show(load(state), args.max_rounds)


def cmd_check(args: argparse.Namespace) -> None:
    codex = find_codex(args.codex)
    version = _run([codex, "--version"]).stdout.strip()
    print(f"{version}, signed in, model {preflight(codex, args.model)}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    codex_args = argparse.ArgumentParser(add_help=False)
    codex_args.add_argument("--model", default="astra", help="family or exact model name")
    codex_args.add_argument("--codex", default="codex", help="Codex executable")
    limit = argparse.ArgumentParser(add_help=False)
    limit.add_argument("--max-rounds", type=int, default=5)

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("check", parents=[codex_args])
    p.set_defaults(run=cmd_check)
    p = sub.add_parser("review", parents=[codex_args, limit])
    p.add_argument("plan")
    p.add_argument("--effort", default="high")
    p.add_argument("--timeout-min", type=float, default=45)
    p.set_defaults(run=cmd_review)
    p = sub.add_parser("respond")
    p.add_argument("plan")
    p.add_argument("id")
    p.add_argument("action", choices=("fixed", "rejected"))
    p.add_argument("note")
    p.set_defaults(run=cmd_respond)
    p = sub.add_parser("status", parents=[limit])
    p.add_argument("plan")
    p.set_defaults(run=cmd_status)

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except ReviewError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
