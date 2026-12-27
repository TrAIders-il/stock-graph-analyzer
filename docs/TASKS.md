# Task backlog for Claude

Pick a task by ID ("do T2"), or ask for the next one. The orchestration steps are in
`.claude/skills/task-runner/SKILL.md`.

Ordered from most to least important. Facts were checked against `devel` at `edd25e1`
(2026-12-27) by reading code and pull requests. Nothing was run. Re-check before starting.

**State:** `ready` can start now · `decision` needs the owner's answer first · `waiting` depends on another task · `done` finished.

| ID | Task | State | Algorithm change |
|---|---|---|---|
| T1 | Net % in the two-way report grid | done | no |
| T2 | Fees as a share of gross profit | done | no |
| T3 | Monthly loss limit in the broker router | decision | check with the gate |
| T4 | Retire the "3M" setup | decision | yes |
| T5 | Ticker archive | decision | no |
| T6 | Document the idea-to-merge work flow | decision | no |
| T7 | Swing setup: pullback to a moving average | decision | yes |
| T8 | Add three trending tickers | decision | check with the gate |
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
- [x] Add gross result (net + fees) and fee share (fees / gross) to `measure`.
- [x] Leave the share empty when gross is zero or negative.
- [x] Show both per strategy and per ticker.
- [x] Tests for profit, loss and no trades.

**Done when:** each strategy row shows gross, fees, net and fee share.

## T3. Monthly loss limit in the broker router
**Already there:** order cap and daily loss limit ($300 / $30 defaults) in `stockanalyzer/brokers/config.py` and `router.py`. The router is not wired into the bots.

**Decision needed:** the monthly amount, and whether the daily $30 stays.

**Files:** `brokers/config.py` (`RouterSettings`), `brokers/router.py` (`realized_today`, `on_open`), `brokeraccounts.py`, `ui/broker.py`, `db/models.py` plus an Alembic revision if stored per account, `tests/test_brokers.py`, `tests/test_broker_accounts.py`.

**Steps**
- [x] Check how far back the connectors return fills: a full month is not guaranteed (`docs/plans/2026-12-27-backlog-batch-plan.md`, section 5).
- [ ] Owner: choose a stored record of fills (schema change) or the virtual book as the source.
- [ ] Add the limit to the settings; an account may only lower the server value.
- [ ] Skip new entries when the month's realised loss reaches it. Exits must still work.
- [ ] Tests: under the limit, at the limit, month rollover, exits while blocked.

**Done when:** an entry is refused with a clear reason once the month's limit is hit.

## T4. Retire the "3M" setup
**Decision needed:** what "3M" means. No module in `stockanalyzer/setups/` has that name. "Momentum 3 Markets" is a long-term portfolio bot added on 2026-12-27 (`docs/portfolio-bots.md`).

**Done when:** the named item no longer opens new trades, past trades still show in reports, and there is a `algolab/LEARNINGS.md` entry.

## T5. Ticker archive
**Already there:** a 5-minute bar archive (#57): `scripts/archive_bars.py`, `.claude/skills/bar-archive/`.

**Decision needed:** is that the archive meant, or a list of parked tickers that leave the radar but keep their history?

## T6. Document the idea-to-merge work flow
**Already there:** skills `setup-scout`, `setup-lab`, `algo-gate`, `trade-query`; `[ALGO]` rules in `CLAUDE.md`.

**Decision needed:** what Astra does in this flow. Nothing in the repo mentions it.

**Steps**
- [x] Write `docs/workflow.md`: idea, spec, backtest, gate, pull request, approval.
- [x] `scripts/algo_gate.py` now compares with `origin/devel` by default.
- [ ] Add where Astra fits.

**Done when:** one page that a new session can follow.

## T7. Swing setup: pullback to a moving average
**Already there:** the swing plan detects "Pullback to 20-EMA" (`stockanalyzer/explain/swing.py`, `_detect_long_setup`).

**Decision needed:** what "±25%" measures, from which average, and the stop and target.

**Design check:** modules in `setups/` judge 5-minute bars with `SetupContext`. A multi-day swing may not fit; settle this before coding.

**Steps**
- [ ] Read `algolab/LEARNINGS.md` (ruled out and open hypotheses).
- [ ] Spec card and pre-registered pass rule (`setup-lab`, sections 1 and 3).
- [ ] Module, `SETUPS` entry, no-look-ahead test (`tests/test_setups.py`).
- [ ] Backtest with a holdout. Keep it backtest-only; going live is a second pull request.

**Done when:** the backtest result is recorded in `algolab/LEARNINGS.md`, pass or fail.

## T8. Add three trending tickers
**Decision needed:** which tickers, and where: the radar (stored in the database, per user, added in the app) or also `.claude/skills/bar-archive/tickers.txt`.

**Done when:** the tickers are scanned and the date is noted for later comparison.

## T9. IBKR paper orders
**Already there:** connectors (#34), Broker page without orders (#36), plan in `docs/plans/2026-11-29-broker-integration-plan.md`, rollout plan and team questions in #65.

**Waiting for:** T3 and the answers on #65. Then split #65's first stage into its own task here.

## T10. Scale up the stake
**Already there:** `STAKE_USD = 1000` in `stockanalyzer/costs.py`.

**Waiting for:** T1 showing profit after fees over at least 30 trading days (`rangereport.MIN_DAYS`), and T3.
