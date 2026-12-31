# Review after the execution changes

The [Astra review with Opus findings](astra-opus-review.md) updates the readiness decision and repair order below.

Scope covers the working tree on review/gate-math-64ef514 at 46c1d82 including pending files. This is the order of work before tuning entries. Keep the broker disconnected.

| Area | Judgment | Next proof |
| --- | --- | --- |
| Execution and accounting | Keep the independent exit checks, FIFO carry-in, ledger deduplication, cash reservations and causal replay checks | Reconcile broker events across restart |
| Leveraged funds | Related holdings are checked, but the replay can see a different underlying | Match live and replay decisions on a frozen mapping |
| Algorithm gate | More informative economics, incomplete coverage | Require evidence for each affected strategy |
| Five research variants | Suitable for exploration | Repair the comparison before ranking |

[Reported attribution](attribution.md) goes from +$1,386 to +$642 after costs and +$425 after execution changes. The last comparison also changes trade count from 130 to 113. These are known sessions. Preserve the baseline and reconcile added, skipped and repriced trades individually.

## Implementation status for Astra

Review branch `review/gate-math-64ef514` at 46c1d82 plus working tree changes. The sections below this update are the original findings.

| Area | Implemented | Verification still needed |
| --- | --- | --- |
| USD orders | $0.01 per share, minimum $2.50 per order. Entry and stop math include modeled drag. Reprice pending orders on activation. Existing booked rows retain their fee. | Compare account statement with order totals, particularly the 2% stock cap, small orders, ETF coverage and any SEC or TAF pass-through. |
| IBKR | Separate pending and confirmed zero commission, reconcile execution IDs across reconnects, reserve cash, check stops and sibling orders. All-or-none entry requested with protective stop transmitted last. | Validate broker support and partial execution protection, cancel/replace and disconnect behavior on paper. An unprotected partial blocks further orders and requires intervention. |
| Replay and gate | One fund mapping, independent results, chronological shared account, per-strategy coverage and explicit exit controls. | Use the actual account's owner links. Full history requires complete sessions. The day replay cannot certify swing, broker or portfolio changes. |
| Shadows | Daily marked P&L including carry-in, five-session blocks, 30 changed dates, Holm correction across the five variants. | Record the evaluation date before the forward run. Check complete session coverage and capital assumptions. |

### Reproduction and limitations

- Apply migrations through `20261229_02` on disposable PostgreSQL. Run the ledger contention test and confirm restart recovery. Historical zero commissions are reclassified as unknown during upgrade. Broker statement history is needed to resolve older executions missing from the gateway.
- Use `--owner` on replay, gate and shadows for the stored links. Without it the driver uses classified fund names. The simulated shared account starts at $10,000, allows immediate reuse of sale proceeds and orders ties by ticker then trader. Enter `--monthly-data-usd` to charge each calendar month touched once. The virtual book models fractional shares. The router uses whole shares. The Tel Aviv sleeve retains its original estimate.
- The replay driver normalizes both trees with the same USD commission and drag. Each tree still decides which trades to take. Gate totals represent the two resulting books. The model uses the minimum for small orders while account-specific cap precedence is unresolved. Regulatory charges are included only when reported in actual commission. A broker report with an actual charge replaces the estimate once.
- A single cached SNDQ session on 23 December 2026 completed with one trade and zero parity differences. The 24 December cache failed the required print check. This is a check of execution and data coverage. Re-run attribution on complete sessions before drawing conclusions.
- Existing execution pins remain subject to the separate review in [pinned-functions.md](pinned-functions.md). Broker connectivity and PostgreSQL were unavailable for this implementation check. No setup parameters were tuned.

## Selected broker — Interactive Israel via IBKR

This supersedes the Alpaca priority below. Keep Alpaca findings as optional adapter work. Verify account permissions and pricing against an Interactive Israel statement before live use.

- [Published schedule](https://www.inter-il.com/commission/) and [13 December 2026 tariff](https://www.inter-il.com/wp-content/uploads/2026/12/תעריפון-עמלות-13.12.2026.pdf), page 1. Model US USD shares and ETFs at $0.01 per share with $2.50 minimum per side. The US stock cap is 2% of transaction value. Verify ETF cap coverage and precedence when the cap falls below the minimum before certifying affected trades. Options require a separate contract schedule.
- Replace flat ORDER_FEE and ACCOUNT_FEE assumptions across sizing, cash reservations, stop risk, simulated fills, replay and gate. Price each separately billed order using actual fund units. Test 249/250/251 shares at $20, 500 shares at $20 ($10 round trip), split exits, partial executions and low-value cap cases. Keep SEC/TAF sell charges effective-dated where applicable. Separate monthly data costs from trade costs and report both net totals.
- brokers/ibkr.py 140 defaults missing commission to zero. Preserve pending versus confirmed zero, reconcile by execution ID and currency, replace estimates once and avoid duplicating regulatory charges already reported. Verify late statements, restart, partial stop coverage and delayed quote handling in paper mode. Recompute attribution before interpreting historical results.

## 1. Broker and protection first

- brokers/alpaca.py 137–155 reads closed orders as single executions. router.py requests fills from zero. At 50 returned orders the adapter raises, so history growth can halt new entries indefinitely. A missing filled_at becomes epoch zero and can put today's sale outside the loss check. Page actual executions with durable IDs and overlap on restart. Quarantine unknown timestamps and incomplete pages. Preserve the block on uncertainty. Test 51 orders, a repeated page and a partial fill canceled across midnight ET.
- alpaca.py 119 and 256–260 truncates fractional quantities. Reject unsupported fractions before conversion. router.py 215–221 counts matching sell orders by stop price and quantity. Verify active protective order type and state, remaining shares and sibling cancellation against broker snapshots. Demonstrate what protects a partial position while further entries are blocked. Test rejected replacement, disconnect and restart with an existing position.
- alpaca.py reports zero commission and router.py 196–198 estimates a fee for falsy values. Separate unknown, confirmed zero and actual fees. Reconcile one fee per order across partial executions and late corrections. Require matching cash, FIFO basis and daily loss including overnight inventory. Run the ledger migration and contention tests on disposable PostgreSQL before paper integration.

## 2. Make replay and the gate agree with execution

- scripts/algo_replay_ab.py 390–398 caches missing quote type as an empty list. Lines 418 and 1159 infer links from names while router.py loads the owner's links. Freeze the same resolved overrides, source and direction in both runs. Invalidate ambiguous caches. Require an explicit unresolved result for unknown classifications. Test an inverse pair, two related funds, a manual override and a genuine stock. Use the fund's own bars for fills, spread and risk. Never multiply its observed return by leverage again.
- scripts/algo_gate.py 615–620 only records unobserved names as reasons. Map edits to impacted bots including shared dependencies. One observed bot must not clear a second edited dormant bot. Return inconclusive for missing evidence and allow unrelated dormant bots. Test both cases and require explicit parent IDs for new exit variants in algo_replay_ab.py 818–820.
- Compare both independent strategy economics and one chronological account with overlapping holdings, costs, released proceeds and identical tie breaking. Require full session coverage and distinguish no signal, no executable liquidity and missing data.

## 3. Repair shadow evidence before choosing setups

- algolab/shadows.py 296–345 assigns full net results to entry dates and omits unresolved outcomes from returns. Separate entry cohorts from daily marked equity. A Monday entry closed Wednesday must not book Wednesday's gain Monday. Mark open positions through the cutoff and withhold rankings if marks are missing. Keep known and forward samples separate. Carry realized gains, losses and fees into available cash under the account policy.
- Lines 349–358 and 387–393 use individual t thresholds despite the family rule in algolab/LEARNINGS.md around 1405. Thirty identical nonzero daily differences divide by zero. Handle zero variance explicitly. Freeze all five hypotheses and the evaluation date, retain zero days, require 30 changed dates per comparison, use paired date blocks for dependence and apply Holm across the family. Report effect size, uncertainty, worst drawdown and results without the best day. Test constant deltas, an unresolved loser and five simultaneous comparisons.
- Only then compare targets and stops by fund volatility, spread and session. Freeze settings before fresh evaluation. Do not promote on historical attribution or a favorable individual shadow label.

## Delivery checks

Include untracked migration, repository, shadow module and tests in the review package. Verify a clean checkout. Keep production deployment separate from this review. Retain the [operational follow-ups](follow-ups.md) for quote freshness, portfolio FX verification and database checks.

## Focused verification

125 passed and 7 failed across test_bot_execution_restore, test_broker_ledger, test_exit_protection, test_audit_defects and test_shadows. All failures match the [seven documented changes](pinned-functions.md). Review the six function changes and manual close call before updating any expectations. Preserve behavioral tests for stale quotes, exit ordering and failed entry rollback. No database integration, broker connection or full replay was run for this review.

