# Plan: first batch from the task backlog

Date: 2026-12-27. Base: `devel` at `edd25e1`. Baseline on that commit: 919 tests passed, 14 skipped;
`ruff check --select E9,F .` clean.

## 1. Goal
Add a backlog Claude can execute, then do every task in it that needs no owner decision and changes
no bot decision.

## 2. Scope

| Task | In this batch | Why |
|---|---|---|
| Backlog and `task-runner` skill | yes | the base for everything else |
| T1 net % in the two-way grid | yes | ready |
| T2 fees as a share of gross | yes | ready |
| T6 work flow page | partly | Astra's role is unknown; the rest is documented |
| Gate default base (found under T6) | yes | the gate compares with `origin/dev`, work goes to `devel` |
| T3 monthly loss limit | no, investigated | needs an amount, and a source for a month of results |
| T4, T5, T7, T8 | no | each needs an owner decision |
| T9, T10 | no | wait for other tasks |

Out of scope: any `[ALGO]` change, schema changes, open pull requests #65, #70, #72, #73.

## 3. Order and acceptance

Each step is one commit. A step starts only when the one before it passes its own tests.

### Step 1. Backlog and skill
Files: `docs/TASKS.md`, `.claude/skills/task-runner/SKILL.md`, this plan.
Done when: every task has a state, its files and a definition of done.

### Step 2. T1, net % in the grid
- `rangereport.MEASURES` gains `range_pct` ("Result %"). `measure` already computes it.
- `ui/range_reports._explore` formats it as a signed percent with two decimals, coloured around 0.
- A caption says what the percent is out of: $10,000 per bot that traded in that cell.
- Test: every grid cell equals `measure` of the same trades.

Risk: cells with different bot counts have different bases. The caption states it.

### Step 3. T2, fee share
- `rangereport.measure` gains `gross_usd` = result + fees, and `fee_share` = fees / gross in %.
- `fee_share` is empty when gross is zero or negative: a share of a loss means nothing.
- Both appear in the group tables (bots, tickers, one-dimension Explore) and as grid measures.
- Tests: profit, loss, no trades, and gross adds up across a split.

### Step 4. Work flow page and gate default
- `scripts/algo_gate.py` picks the first existing of `origin/devel`, `origin/dev`, `origin/master`.
- `docs/workflow.md`: idea, spec, backtest, gate, pull request, approval.
- Test for the order of the base refs.

### Step 5. Verify and ship
- Full `pytest`, `ruff`, `scripts/algo_gate.py --base origin/devel`. Expected: no algorithm change.
- Render the Explore screen with invented trades and look at it.
- `scripts/bump_version.py`, update `docs/TASKS.md`, draft pull request to `devel`.

## 4. Overlap with open pull requests
#73 (which includes #72) edits `rangereport.measure` and `ui/range_reports.py`. This batch stays
independent of it, so whichever merges second resolves small conflicts: keep both sets of keys in
`measure` and both sets of columns, and take the higher `VERSION`.

## 5. T3 finding
The router reads results from `Broker.fills(since)`. The connectors do not promise a month of history:
IBKR's `reqExecutions` returns recent executions only, and the Alpaca connector lists closed orders
without paging. A monthly limit built on them could under-count and keep trading. It needs a stored
record of fills (a schema change) or the virtual book as the source. Owner to decide.
