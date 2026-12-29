# Task backlog for Claude

Pick a task by ID ("do T2"), or ask for the next one. The orchestration steps are in
`.claude/skills/task-runner/SKILL.md`.

Ordered from most to least important. Facts were checked against `devel` at `edd25e1`
(2026-12-27) by reading code and pull requests. Nothing was run. Re-check before starting.

**State:** `ready` can start now · `decision` needs the owner's answer first · `waiting` depends on another task · `done` finished · `skipped` the owner dropped it for now.

| ID | Task | State | Algorithm change |
|---|---|---|---|
| T1 | Net % in the two-way report grid | done | no |
| T2 | Fees as a share of gross profit | done | no |
| T3 | Monthly loss limit ($150), from stored fills | ready | check with the gate |
| T4 | Suggest retiring a setup that failed for 3 months | ready | no |
| T5 | Run the algo gate on the long bar archive | skipped | no |
| T6 | Document the idea-to-merge work flow | decision | no |
| T7 | Swing setup: reversion to the 20 EMA | ready | yes |
| T8 | Propose three trending tickers from data | ready | no |
| T9 | IBKR paper orders | waiting (T3, #65) | yes |
| T10 | Scale up the stake | waiting (T1, T3) | yes |

---

## T1. Net % in the two-way report grid
**Goal:** see every strategy x ticker as percent of the account, not only dollars.

**Already there:** daily report (#66, #67), range reports with week and month tables and the Explore grid (#68).
`rangereport.measure` already returns `range_pct`.

**Files:** `stockanalyzer/rangereport.py` (`MEASURES`, `grid`), `stockanalyzer/ui/range_reports.py` (`_explore`), `tests/test_rangereport.py`.

**Steps**
- [x] Check #72 and #73. #73 adds net % to the group tables; it was not duplicated.
- [x] Add `range_pct` to `MEASURES`.
- [x] In `_explore`, format it as a percent and colour around 0.
- [x] Test a grid cell against its own trades.

**Done when:** Explore offers "Result %" for any two dimensions, and tests pass.

**Note:** `range_pct` is out of $10,000 per bot active in that group, so cells with different bot counts have different bases. Say so on the page.

## T2. Fees as a share of gross profit
**Already there:** $2.50 per order (`stockanalyzer/costs.py`), entry fee gate (#59), `fees_usd` in totals and in the grid (#68).

**Files:** `stockanalyzer/rangereport.py` (`measure`, `MEASURES`), `stockanalyzer/ui/range_reports.py`, `tests/test_rangereport.py`.

**Steps**
- [x] Add gross result (net + fees, and the execution cost since 2026-12-29: `docs/accounting.md`) and fee share (fees / gross) to `measure`.
- [x] Leave the share empty when gross is zero or negative.
- [x] Show both per strategy and per ticker.
- [x] Tests for profit, loss and no trades.

**Done when:** each strategy row shows gross, fees, net and fee share.

## T3. Monthly loss limit in the broker router
**Decided (2026-12-27):** $150 a month. Store every real fill in the database and count the month from it.

**Already there:** order cap and daily limit ($300 / $30) in `brokers/config.py` and `router.py`. The router is not wired into the bots.

**Files:** `db/models.py` plus an Alembic revision, a new repository in `db/repositories/`, `brokers/config.py`, `brokers/router.py`, `brokers/poller.py` (check where fills can be collected), `brokeraccounts.py`, `ui/broker.py`, `tests/`.

**Steps**
- [x] Check how far back the connectors return fills: a full month is not guaranteed.
- [ ] Table of fills, unique per broker execution, scoped by user.
- [ ] Record fills as they are seen; recording twice changes nothing.
- [ ] `monthly_loss_limit_usd` (server default 150; an account may only lower it).
- [ ] Refuse new entries at the limit. Exits and stop moves still work.
- [ ] Tests: under, at, month rollover (New York), duplicates, exits while blocked, migration up and down.

**Done when:** an entry is refused with a clear reason once the stored month's loss reaches the limit.

## T4. Suggest retiring a setup that failed for 3 months
**Decided:** "3M" means three months. Where a bot failed over that period, propose retiring its setup, above all when it is a variant of another setup. A suggestion only; retiring stays a separate `[ALGO]` pull request.

**Proposed rule (confirm in review):** last 90 days; net result after fees below zero; at least 30 trading days with a closed trade (`rangereport.MIN_DAYS`), otherwise "too early". For a variant, show its siblings' result beside it.

**Files:** `stockanalyzer/rangereport.py` (`attention` or a new function), `stockanalyzer/ui/range_reports.py`, `traders.py` (which bot is which variant), `tests/test_rangereport.py`.

**Done when:** the Reports page lists the candidates with their numbers, and no bot changes.

## T5. Run the algo gate on the long bar archive
**Skipped by the owner (2026-12-27).** T7 is tested on the data that is available without it.

**Decided:** a full bar archive reaching back further than two months, so the gate can run on much more data.

**Already there:** 5-minute archive back to 2020 (#57): `bar_archive.load`, `scripts/archive_bars.py`. `scripts/algo_replay_ab.py` reads yfinance only (about 60 sessions).

**Known limits:** the archive has no pre-market bars (Silver Bullet reads them) and some volume glitches.

**Steps**
- [ ] Report coverage of the archive (`scripts/archive_bars.py status`); needs `BAR_ARCHIVE_URL`.
- [ ] `algo_replay_ab.py --source archive`, with `--from/--to`; default stays yfinance.
- [ ] Say in the report which source ran and which setups lack their input.
- [ ] Tests on a small stored sample, no network.

**Done when:** the gate replays months from before yfinance's window.

## T6. Document the idea-to-merge work flow
**Already there:** skills `setup-scout`, `setup-lab`, `algo-gate`, `trade-query`; `[ALGO]` rules in `CLAUDE.md`.

**Decision needed:** what Astra does in this flow. Nothing in the repo mentions it.

**Steps**
- [x] Write `docs/workflow.md`: idea, spec, backtest, gate, pull request, approval.
- [x] `scripts/algo_gate.py` now compares with `origin/devel` by default.
- [ ] Add where Astra fits.

**Done when:** one page that a new session can follow.

## T7. Swing setup: reversion to the 20 EMA
**Decided:** a new setup, not the existing pullback. Daily bars, EMA 20. A stock that fell more than 20% below the average is traded back toward it, held as a swing.

**To settle in the spec:** entry trigger (first green close is the proposal), stop (below the low of the fall), target (the average), maximum holding time.

**Design check:** `setups/` judges 5-minute bars through `SetupContext`; this one is daily. Design how it is tested before coding. "Rebound Select 50" (`docs/portfolio-bots.md`) is close: compare.

**Steps**
- [ ] Read `algolab/LEARNINGS.md`.
- [ ] Spec card and pre-registered pass rule (`setup-lab`).
- [ ] Backtest with a holdout, backtest-only. Own `[ALGO]` pull request.

**Done when:** the result is in `algolab/LEARNINGS.md`, pass or fail.

## T8. Propose three trending tickers from data
**Decided:** Claude proposes from data; the owner picks.

**Steps**
- [ ] Define the trend measure and the liquidity floor, and say them with the list.
- [ ] Rank candidates on current daily bars (needs network access to market data).
- [ ] Owner picks three; note the date.

## T9. IBKR paper orders
**Already there:** connectors (#34), Broker page without orders (#36), plan in `docs/plans/2026-11-29-broker-integration-plan.md`, rollout plan and team questions in #65.

**Waiting for:** T3 and the answers on #65. Then split #65's first stage into its own task here.

## T10. Scale up the stake
**Already there:** `STAKE_USD = 1000` in `stockanalyzer/costs.py`.

**Waiting for:** T1 showing profit after fees over at least 30 trading days (`rangereport.MIN_DAYS`), and T3.
