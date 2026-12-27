# From idea to merge

| Step | What | Tool |
|---|---|---|
| 1. Idea | Score and rank ideas before writing code | `setup-scout` skill |
| 2. Spec | Rules a program can decide, and a pass rule written before the first run | `setup-lab` skill, sections 1 and 3 |
| 3. Backtest | Bar by bar, with a holdout | `setup-lab`; 5-minute history from `bar-archive` |
| 4. Change | One task, one branch from `devel` | `task-runner` skill, `docs/TASKS.md` |
| 5. Gate | Does any bot decision change? | `python scripts/algo_gate.py`, `algo-gate` skill |
| 6. Pull request | Draft, to `devel`. `[ALGO]` title and section when the gate says `BLOCKED` | `CLAUDE.md` |
| 7. Approval | The owner approves every `[ALGO]` pull request before it merges | |
| 8. Look back | What the bots did with it | Reports page, `trade-query` skill, `algolab/LEARNINGS.md` |

Open question: where Astra fits.
