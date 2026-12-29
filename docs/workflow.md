# From idea to merge

| Step | What | Tool |
|---|---|---|
| 1. Idea | Score and rank ideas before writing code | `setup-scout` skill |
| 2. Spec | Rules a program can decide, and a pass rule written before the first run | `setup-lab` skill, sections 1 and 3 |
| 3. Plan review | Claude writes the plan, Codex (Astra) attacks it until no serious finding is open | `plan-review` skill |
| 4. Backtest | Bar by bar, with a holdout | `setup-lab`; 5-minute history from `bar-archive` |
| 5. Change | One task, one branch from `devel` | `task-runner` skill, `docs/TASKS.md` |
| 6. Gate | Does any bot decision change? | `python scripts/algo_gate.py`, `algo-gate` skill |
| 7. Pull request | Draft, to `devel`. `[ALGO]` title and section when the gate says `BLOCKED` | `CLAUDE.md` |
| 8. Approval | The owner approves every `[ALGO]` pull request before it merges | |
| 9. Look back | What the bots did with it | Reports page, `trade-query` skill, `algolab/LEARNINGS.md` |

Astra is the reviewer in step 3 only: it reads and criticises, in a read-only sandbox, and
never writes code. The review comes before the first backtest, so the rules are not bent to
fit the results. Small, reversible changes can skip step 3.
