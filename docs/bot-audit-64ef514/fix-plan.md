# Fix plan for devel 64ef514

**Decision** — Keep research and paper observation separate from eligibility for funded trading. Correct the measurement system first. Preserve the identifiers, history, switches and pins of existing bots. Give changed strategies new names and record their parent. Reproduce the old baseline before changing any behavior.

These findings and probes describe the unmodified baseline, so the text below still says what was wrong there. The next table says what this branch did about it.

## Before setup optimization, status on 2026-12-30

| Step | State | Open |
|---|---|---|
| 1 · Exposure conflicts, protective stops | Done for paper trades. A bot never holds two tickers on one underlying, or one it cannot place | IBKR's link between the three orders needs a paper account |
| 2 · Fills, commissions, costs | Done. One net result in every report, export and engine | One real statement: the 2% cap, whether it covers ETFs, regulatory charges |
| 3 · Replay against the running app | Setups: 29 of 29 the same as the worker's own code. Reversal bots: 1 of 16, so not to be replayed. [replay-parity.md](../replay-parity.md) | The trades the NUC really booked |
| 4 · One shared account | Done and checked against a second ledger. Two months give no evidence of profit ([LEARNINGS](../../algolab/LEARNINGS.md)) | More sessions |
| 5 · Setup optimization | Not started | |

## Status on 2026-12-29

**Everything in the plan that is code is written. Nothing is released**, and what needs new market days, a PostgreSQL server or a broker account has not been shown yet.

| Item | State | Where it is proven |
|---|---|---|
| 1 · Decision time, 30-minute input | Done. One `asof.decision_at` for every engine | `test_causal_decisions.py`, `test_asof.py` |
| 2 · Causal fills | Done. Same event order and the same dollars in the book, replay and harness. Target-first is reported as an upper bound. The virtual book still assumes that an order fills in full | `test_causal_decisions.py`, `test_exit_protection.py`, `test_execution_contract.py` |
| 3 · No future information | Done, all five rows of the table | `test_no_future_data.py` |
| 4 · Costs once | Done. Rows that cannot be priced are counted and certify nothing | `test_accounting.py`, [accounting.md](../accounting.md) |
| 5 · Exposure and router | Done against the simulated broker. The router is still connected to nothing | `test_broker_ledger.py`, `test_execution_contract.py` |
| A · Failing examples, gate errors | Done. Each line of [checks.txt](checks.txt) that describes a defect has a test | `test_audit_defects.py` (39 of 42 fail on `64ef514`) |
| B, C · Attribution | Done on three funds, October 27 to December 23. Costs explain −$744 of what `64ef514` reported, time and fills −$217 | [attribution.md](attribution.md) |
| D · Strategy experiments | Five shadows, each with one changed rule and a parent. Two of them are the registered comparison since 2026-12-30. They trade nothing. **No prospective result exists yet**, and the other ideas in [bots.md](bots.md) are still ideas | `algolab/shadows.py`, `test_shadows.py` |
| E · Portfolio bots | Done in code: missing bars, daily exchange rate, restart, daily reconciliation. **The holdout, risk review and deployment decision are for people** | `test_portfoliobots_operations.py` |

### Status on 2026-12-30, after the [review of phases 1 to 3](astra-opus-review.md)

| Recommendation | State | Where it is proven |
|---|---|---|
| 1 · Protect held shares, one causal clock | Done against the simulated broker and stand-in clients. **IBKR's linkage of the three orders needs a paper account** | `test_broker_exits.py`, `test_brokers.py`, `test_broker_adapters.py` |
| 2 · Same instruments and one account in replay and live | Done. Inputs and fund links are frozen in a manifest and both sides share one cash account | `test_etf_links.py`, `test_algo_replay_ab.py` |
| 3 · Reports and shadow evidence | Done: journal fills, RSI, idea identity, range by day, one registered design | `test_papertrade.py`, `test_rangereport.py`, `test_shadows.py` |
| 4 · Calibrated gate | Done. Correct and better are judged apart | `test_calibrate.py`, `test_algo_gate.py`, [algo-gate.md](../algo-gate.md) |
| 5 · Broker reconciliation, tariff | Done in code. **The 2% cap, whether it covers ETFs, and regulatory charges need the owner's statement** | `test_broker_ledger.py`, `test_accounting.py` |

The hold on funded use and on choosing setups stays. The seven pinned functions stay unapproved
until someone other than their author reviews them.

What is left before a release is in [follow-ups.md](follow-ups.md).

All source paths and line numbers refer to the reviewed commit. [Results and scope](README.md) · [Bot decisions](bots.md) · [Gate specification](gate.md) · [Executable examples](checks.txt)

## P0 · Correct the time and price of each decision

### 1. Remove future prices from the 30-minute input

`analysis/asof.py:50–54,86–104` under `stockanalyzer/` selects rows by start time. `replay.py:448–465` passes the complete historical half-hour. At 09:45 ET the five-minute bar finishes at 09:50, but the 09:30 half-hour finishes at 10:00. AMD on 2026-12-23 supplied a close of 476.675 and volume of 2,839,591 versus 478.010 and 2,351,820 through 09:50. The D5 frame is preferred for the swing decision and also contributes levels. Independent five-minute pattern detection does not use that frame. Do not attribute every losing trade to this leak.

- Establish a single timezone-aware `decision_at` separate from the printed bar start. For completed five-minute bars use start + 5 min. For quotes use the actual receipt time and availability metadata.
- Generalize `scored_bots._half_hours` (99–110) to the shared analysis layer. Take rows with end ≤ decision time and aggregate the forming interval from known five-minute prints. Require aligned sessions, complete constituent coverage and no duplicated last interval. Keep daily partials restricted to the same instant.
- Fix `analysis/asof.py:115` too. `higher_trend` can choose D5 ahead of M6 when M1 is absent. A claimed daily trend should require daily data or an explicit unknown state.
- Test by mutating the 09:50 and 09:55 bars and the completed half-hour after a 09:50 decision. Every earlier feature, stop, score and order must be identical. Test partial, exact boundary, post-DST, half day and missing-bar cases. Compare all changed decisions, not just P&L.

### 2. Make fills causal and executable

`replay.py:548–572` manages on the close before marking that same bar's low, high and close. `radar_worker.py:545–589` opens first and then manages and marks a single quote. `db/repositories/trades.py:260–270` marks through a stop at its exact price. `replay.py:327–337` does the same in R. A long from 100 with stop 99 and next open 95 can book −1R even though a fill at 95 would be −5R before costs.

Use one event sequence across worker, UI, practice book and harness.

1. Apply prior working orders at the open, including gaps and order type. For a long sell stop use the worse of open and stop before modeled slippage if gapped through. Respect limit protection and possible nonfills. Keep raw and modeled fills.
2. Process stops and targets active during the interval. With OHLC only, use adverse ordering for unknown sequences and also report optimistic bounds. A newly filled buy stop may have been hit before a subsequent low. Avoid discarding all such losses. Track halts, data gaps and partial fills explicitly.
3. Finalize features, then publish new stops and orders with an effective timestamp after the observation. For close-driven entries use the next available executable quote or next open. A resting order must have existed in advance. Recheck stop geometry, size, room and fees at fill.
4. Flatten on the exchange calendar with a defined cutoff, cancellation and reconciliation. `_day_trade_due` uses close minus two minutes, while replay forces last close at a bar-start timestamp. Disallow entries whose first executable bar is beyond cutoff. Give exits a heartbeat independent of analysis success, stale plans, assignment changes and symbol refresh. `process_analysis` currently returns before servicing exits when no plan exists.
5. Test a 100/99 long with a low of 99.50 and close triggering a new stop at 100.02. The new stop must not hit that earlier low. Add gaps, dual hits, Friday, no fresh plan, 12:58 ET, late restarts and exact entry/exit-time tests. Regression proof requires matching events and dollar cash flows across engines.

### 3. Eliminate conditional use of future information

| Evidence | Required repair and test |
|---|---|
| `setups/double_bottom.py:find_bottoms/find_entry` needs a higher low on P2+1 but allows a buy stop on P2+1. The same bar can also invalidate an otherwise filled trade. | Confirm after P2+1, then arm from P2+2, or define a separate provisional order before confirmation and count failed confirmations. A bar that breaks the neck before confirming P2 cannot earn the old fill. Compare with the close-confirmation experiment separately. |
| `setups/silver_bullet.py:102` and `setups/base.py:105–116` condition a resting midpoint fill on the fill bar's QQQ close. A stale previous QQQ bar can also pass. | Require the latest fully observed proxy before the working interval, same session with a staleness bound. Cancel or defer if missing. Changing the proxy close during a fill cannot change eligibility. |
| `setups/harness.py:run_day` and `replay.py:410` use whole-day completeness for earlier signals. `setup_bots.py:105–113` checks elapsed slots only through the last print. | Use scheduled slots through the decision time, rejecting stale quotes and duplicate/missing opens. A late outage flags an unresolved exit and never erases an earlier order. Perturb afternoon bars after an identical morning. |
| `bar_archive.py:244–250` uses a centered 13-bar volume median. The same spike was replaced by 100 on a prefix and 300 after appending later bars. | Preserve raw data and flags. Use past-only robust estimates with an explicit warm-up or quarantine suspicious prints. Re-run volume tests on both. The archive screens in this review used raw volume. |
| `daytrade_backtest.py:234–264` observes a closing break then assigns the earlier range high as entry. `replay.py:44,448` begins at 09:45 even though level fade can trade from 09:30. | Use the shared order engine. Start replay at the open and enforce variant-specific windows. Test the NVDA 09:35 example on 2026-12-11. Separate premarket levels, RVOL and day range from regular-session features. |

## P0 · One ledger, one definition of risk

### 4. Book costs once

`costs.py` sets a $5 fee and a separate execution estimate. `db/repositories/trades.py:217–229,260–267,317–320` sometimes puts spread in exit price. Stop and target branches do not. `replay.trade_r` uses that exit against original risk without the fixed fee. `setups/harness.py:judge` subtracts two cents per share. `scripts/algo_replay_ab.py:361–415` attempts to add the spread back for managed bots and uses rounded R to infer stops. `replay_scan.py:175–183` omits the initial stop, stake, fees and managed flag. A 100→101 managed target with a 99 stop can become 1.02% gross instead of 1%. A scored managed twin has a different fallback.

- Persist raw fill prices, quantity, notional, side, intended and actual timestamps, initial and current stop, target, residual position, fee schedule, spread/slippage and whether already reflected in fills, close reason, strategy version, parent and economic idea ID. Never reverse-engineer a stop from rounded R. Reject uncostable rows from certification and count them.
- Maintain two ledgers. Historical cash statements preserve booked fees and actual prices. Comparable experiments reprice both sides under the same assumptions. Never subtract simulated execution costs from fills that already include them. Sum at full precision and round for display.
- Replace `manage.py:153–156`'s claim that a position cannot lose. On ten shares, 100→100.02 nets −$4.80 after fee alone. A theoretical cost-covering level is entry + (unrecovered fees + estimated execution cost) / remaining shares, rounded up to a valid tick for a long. Label it an estimate. Test slips and gaps. Moving the stop there is a separate exit experiment.
- `costs.entry_check(100,101,102)` passes with −$5 modeled risk. Reject nonfinite numbers, nonpositive quantities, rounded zero distance and any long outside 0 < stop < entry < target at order creation. Validate trailing stops under a separate rule. Check the true stake after share rounding.
- Test known dollar results across the database, reports, exports, replay, UI, fee-zero legacy trades, $1k/$2k and partial exits. Simulated net R and dollar P&L must have the same sign.

### 5. Reconcile exposure before enabling any order routing

`etf_links.py:164–195` contains a same-trader conflict check. `virtualbook.has_open` checks same ticker, switches and prior entry. No call to `etf_links.conflict` was found on that path. The A/B driver applies `blocked_trades` after replay. This removed 25 closed setup rows in the review. Confirm policy explicitly, then enforce it atomically at reservation time on the same map and event ordering in both engines. Preserve all shadow comparisons separately. Same-minute ties need deterministic priority. Portfolio risk must span bots, linked funds and correlated underlying names.

`setup_bots.reference` can return an empty mapping after a failed underlying fetch. `level_fade.reference` then uses the ETF as its own reference. A/B `_setup_trades` and `replay._setup_reads` omit underlying frames. Resolve mappings as of the decision, distinguish unlinked from missing required data, and fail closed on required references. Test a long and inverse pair while the underlying is missing. Replace clamped theoretical ETF fills with timestamped tradable quotes.

`brokers/router.py:59–72,97–129` counts realized P&L only when today's buys equal today's sales by symbol. Buy 10 at 100, sell 10 at 96 and buy one more at 95. Reported realized loss goes from −$40 to $0. Before connecting the router, implement a persistent lot ledger including carry-in, partial exits, commissions, duplicates, restarts, pending commitments and marked losses. Verify concurrent orders cannot overspend the same cash or loss budget. Add stale-feed, orphan-leg and reconciliation kill switches. The router is **not wired to the radar** in this revision. No broker changes were made.

## Delivery sequence and proof

| Change set | Lead | Completion test |
|---|---|---|
| A · Freeze inputs, add failing examples and fix the gate's error handling | Test infrastructure | Every defect in [checks.txt](checks.txt) has a regression fixture. Failures, missing rows and bad parity cannot pass. |
| B · Time, sessions, fills, missing data | Simulation and execution | Prefix-invariant decisions, no retroactive stops, one event stream for replay and shadow execution, explicit unresolved counts. |
| C · Cost ledger and exposure | Book and reporting | Reconcile each fill to cents and every position to shares. Identical economics across drivers. Re-run controls and publish attribution for B and C separately. |
| D · Strategy experiments and swing reachability | Research | One change timestamped per variant. No reuse of the known samples as confirmation. Include rejected trades and realistic capital constraints. |
| E · Portfolio and operational validation | Portfolio and operations | No synthetic executions, correct calendars and FX, safe restart and daily reconciliation. Independent holdout, risk review and explicit deployment decision. |

Keep a reversible migration and parallel read-only reports. On divergence, halt new exposure, preserve protective exits, retain both event logs and restore the prior decision version. Do not overwrite historical trades or refresh execution pins to conceal a failure.
