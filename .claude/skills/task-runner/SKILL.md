---
name: task-runner
description: Pick a task from docs/TASKS.md and drive it to a draft pull request. Use for "next task", "do T2", "what is left", "give me another task".
---

# task-runner — one backlog task, start to draft pull request

One task, one branch, one pull request.

## 1. Pick
- Read `docs/TASKS.md` and `CLAUDE.md`.
- A named ID wins. Otherwise take the first `ready` task.
- For "what is left", list the table and stop.
- For a `decision` task, ask its questions and stop. For a `waiting` task, say what it waits for.

## 2. Check it is still true
- `git fetch origin devel`, then branch from `origin/devel`.
- Look at open and recently merged pull requests that touch the task's files.
- If it is already done, say so, fix the status, and take no further action.

## 3. Plan
- State the files, the change, the tests and whether it is `[ALGO]`, in a few lines.
- `[ALGO]`, a schema change or a new decision: wait for approval. Otherwise continue.

## 4. Implement
- Tests with the change. Follow the conventions in `CLAUDE.md`.
- Stay inside the task. Write other findings down as new backlog rows.
- Parallel helpers are for read-only exploration or review; one writer per branch.

## 5. Verify
- `python -m pytest -q`
- `ruff check --select E9,F .`
- `python scripts/algo_gate.py --base origin/devel --report .local/algo-gate.md`
- `BLOCKED` in a task marked "no" means stop and report it.
- UI changes: run the app as in `CLAUDE.md` and look at the page.

## 6. Ship
- `python scripts/bump_version.py`.
- Update the task's checkboxes and state in `docs/TASKS.md` in the same pull request.
- Ask before committing and pushing. Then open a **draft** pull request to `devel`.
- `[ALGO]`: title and description as `CLAUDE.md` requires. Never merge.
- The repository is public: no account numbers, usernames or personal details.

## 7. Report
What changed, what was run and its result, what was not checked, and the next ready task.
