# Plan: second batch from the task backlog

Date: 2026-12-27. The owner's decisions are recorded per task in `docs/TASKS.md`.

One pull request per step, each on its own branch from `devel` (or stacked until #74 merges).

| Order | Task | Why here | Kind |
|---|---|---|---|
| 1 | T4 retire suggestions | small, read-only | report |
| 2 | T5 archive in the gate | gives T7 its data | tooling |
| 3 | T3 monthly limit | before any real money | schema change |
| 4 | T7 reversion setup | needs T5 | `[ALGO]` |
| 5 | T8 tickers | needs market data access | proposal |

Each step: tests first for the new behaviour, full `pytest`, `ruff`, the algo gate, then a draft pull request.

Still open: T6, where Astra fits.
