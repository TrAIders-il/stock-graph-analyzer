# Measurement contract and release policy

[Results](README.md) · [Bot review](bots.md) · [Fix sequence](fix-plan.md)

*This page describes the first gate candidate. The branch has moved on since: see the [status table](fix-plan.md#status-on-2026-12-29) and [accounting.md](../accounting.md).*

## Implemented in the review worktree

The local worktree `review/gate-math-64ef514` contains a candidate change based on `64ef514`. It is committed as a [checkpoint](checkpoint.md) and has no deployment effect. A portable [code patch](gate-math.patch) includes the calculation, driver, focused tests and research log. Documentation is separate. This is a measurement change. Do not compare old gate R or old cache files directly with new output.

| Area | What changed |
|---|---|
| Input clock | `stockanalyzer/analysis/asof.py` rebuilds an unfinished half-hour from known five-minute prints. Scored conditions use the same path. An exact boundary can use the just-finished half-hour. |
| Evidence | `replay_scan.py` carries original stop, target, size, fee and managed status. `scripts/algo_replay_ab.py` retains the book rows on both sides even when the old scan schema omitted them. It prices setups and bots before aggregation and retains native R for diagnosis. Unresolved fills raise a coverage error. |
| Economics | `scripts/algo_economics.py` computes net dollars, net R against original price risk, full planned stop loss, stressed dollars, binary break-even, estimated reward/risk, and whole-share risk capacity. Quantity sizing is a pure research helper. Live order sizes are unchanged. |
| Coverage | The replay driver rejects empty or unequal sides, missing requested tickers, duplicate days, reported errors, unfinished replay sessions and detected parity failures. Changes to stops, fees, size, duration, signals and exits are visible. Cache keys incorporate QQQ, fund names and the driver. The day scanner invalidates more code changes. |
| Decision | `scripts/algo_gate.py` covers additional decision modules, handles unsuccessful test collection and history errors, passes through `--all-days`, and separates HOLD from engineering failure. A shock or worst-day exclusion can no longer clear a full-sample drop in confirmed mode. Added trades get their own review. A paired direction needs at least 20 dates, p < .05, the existing t threshold and sensitivity checks. |
| Leverage | Reports split detected signed ETF exposures by underlying after the linked-ticker overlay. Unknown names remain unclassified. Dollar P&L uses the traded fund's own prices. This does not repair references used by the original strategy or force a linked-asset ban in live trading. |

**Reading the results.** A legacy R or win-rate trigger still appears as a regression in the A/B report and can return 3. The parent gate holds it for review. A HOLD and a FAIL both block automatic progression with exit 1. Inspect the label. A history error returns 2. A detection-mode block means an algorithm change requires review. A PASS only addresses regression checks. It does not establish positive absolute returns. The release process still requires a human decision.

**Known boundaries.** Selected gap/range days can catch faults but distort frequency, dollar expectancy and tails. The new report withholds block intervals on sampled book variants. Full history means `--history full --all-days`, since `full` alone picks up to 12 sessions per symbol for book bots. `fast` picks 20 on four names. Setup rows cover all replayable sessions, normally omitting the first. Zero-filled date comparisons assume the symbol-day manifest is complete. Both sides missing the same date can escape comparison. Add independent calendar and universe manifests. The parity check is still limited to setup identity, entry and gross R with tolerances. Exact exit/stop paths, reference integrity, zero-trade variants and alternate fills need further work. Legacy setup judges can round R before returning it. The driver recovers exact EOD closes and targets where possible. A future spread-booking change needs explicit per-fill metadata. Scorecard and other legacy reports have not all migrated.

## Correct math for the same long instrument

For entry `E`, original stop `S`, target `T`, unadjusted exit `X`, actual shares `q`, fixed round-trip fee `F` and estimated **round-trip** per-share execution drag `d`, require finite values, `0 < S < E < T` and `q > 0`.

```text
C                = F + q d
gross price risk = q (E − S)
net P&L          = q (X − E) − C
net R            = net P&L / gross price risk
L                = q (E − S) + C
W                = q (T − E) − C
net reward/risk  = W / L
binary p*        = L / (L + W) = (E − S + C/q) / (T − S)
```

When `W ≤ 0` even the target is uneconomic. For trails, partial exits, gaps and timeouts, estimate `Σ p(outcome) × mean(net P&L | outcome)` on independent observations. Include failed orders as zero dollars per eligible opportunity, separately from expectancy per fill. The binary formula alone cannot judge those strategies. R is useful for measuring stop efficiency. Dollars capture stake changes. Portfolio decisions need daily marked NAV after costs, capital commitments and no-trade days.

**Example at the current minimum.** On $1,000 at 100, buy ten shares with a stop at 98.50 and target 101.50. With $5 commissions and $1 estimated drag, a win earns $9 and a loss costs $21. A nominal 1R trade needs **70%** wins to break even, versus 66.7% with commissions alone. At that same stop and a 2R target, break-even is 46.7%. That lower threshold says nothing about how often the farther target is reached.

`costs.entry_check` tests `q(T−E) ≥ $15`, not expected profit. A $300 ceiling implies a minimum gross move of 5% at full deployment. At $120 per share two shares require a 6.25% move. Do not increase size or push a target beyond resistance solely to pass this rule. Retain rejected trades in shadow and distinguish economic impossibility, account size, and an unproven signal. Compared with $1,000 virtual stakes, the router's $300 whole-share screen would admit just 6 of 93 closed neckline entries and 2 of 50 early entries, before any additional constraints.

### Sizing for leverage

Set portfolio and underlying loss ceilings independently of the signal's confidence. Define remaining trade budget `B`, available cash cap `A`, and adverse gap/slippage beyond base drag `g` in dollars per share.

```text
q_cash = floor((A − entry fee) / E)
q_risk = floor((B − F) / (E − S + d + g))
q      = max(0, min(q_cash, q_risk, liquidity limit, exposure limit))
```

The helper implements cash and stop-budget caps with equal entry/exit fees. Participation and aggregate limits remain downstream controls. Neither a stop nor an assumed gap bound guarantees a maximum realized loss. A stop becomes a market order and can execute beyond the trigger, as explained by [Investor.gov](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-15).

For an ETF at 20, stop 19, target 22, fee $5, estimated drag $0.02, $20 risk and ample cash, capacity is 14 shares. An extra $0.50 gap allowance lowers it to 9. The fund is already leveraged. Do not double its P&L or divide its quoted stop distance again. Use signed leverage for exposure monitoring and as an initial approximation to the stock move only. If typical tracking error is comparable to stop width, skip the vehicle or obtain a better execution model. Estimate spread and slippage by instrument and clock from synchronized quotes, with thin-market stress.

## How to avoid rejecting a good change or accepting a bad one

The following is the **next release specification**. It extends the partial implementation above.

1. **Integrity first.** Freeze base SHA, candidate hash, universe effective dates, signed links, adjustment factors, exchange calendars, feature availability, code and cost versions. Record expected and observed bars per session. Require no unexplained missing data or same-input decision drift. Cache by the complete manifest. Include a negative control and a deliberately corrupted fixture.
2. **Keep four experiments distinct.** Entry changes compare all eligible ticker-days, including skipped trades. Exit changes use an explicit parent and exact shared fill, quantity and stop. Sizing changes use paired daily account returns at the same capital and risk ceiling. Entire-book comparisons enforce overlapping cash, common underlying and sector limits. An automatic “most shared” parent can select the wrong control. Never sum shadow variants into an investable equity curve.
3. **Separate horizons.** Intraday replay must run all sessions with early closes and actual eligibility. Swing backtests must carry positions and stop states. Portfolio tests need point-in-time constituents, corporate actions, FX and local exchange times. `backtest.py:38–65` selects forward rallies, drops and chop. Keep those cases as stress fixtures. They cannot estimate ordinary win probability. A 75% win rate over 32 such simulated trades in the frozen probe is not evidence of a 75% live win rate.
4. **Pre-register uncertainty.** Record primary comparison, loss tolerance, acceptable drawdown, smallest worthwhile daily effect δ, trial family and decision dates before observing the next sample. Require both a positive absolute outcome and adequate paired improvement for a profit claim. A replacement aimed solely at reducing risk can instead use a predeclared noninferiority margin and a risk reduction requirement. For example, fewer wins with larger winners can improve net P&L. Keep the original win trigger as a diagnostic.
5. **Respect dependence.** Sum simultaneous trades by date after exposure limits and retain quiet sessions. Compare paired daily differences on one common calendar. The candidate uses 4,000 seeded circular block draws of five sessions. Check longer blocks and leave-one-underlying-out sensitivity. Thirty active or changed dates is a descriptive floor, not proof. For planning, `n_eff ≈ ((1.96 + 0.84) × σΔ / δ)²` for a two-sided 5% test and about 80% power under an independent normal approximation. At σΔ = $20 and δ = $3, this is about 349 independent sessions. Re-estimate required calendar length for serial dependence. Thin data stays under observation.
6. **Protect the holdout.** Fit thresholds only on earlier data, purge all outcomes crossing the next split, and embargo the longest overlapping label horizon. Use chronological walk-forward folds and a sealed final period or prospective shadow log. Keep skipped configurations and failed trials. Apply Holm correction to the registered family or equivalent simultaneous intervals. The reported bootstrap bands are marginal. Repeated parameter searches inflate apparent edge, as discussed by [Bailey and López de Prado](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf).
7. **Report tails before exclusions.** Net dollars per session, dollars per filled trade, per opportunity, drawdown depth/duration, worst day, expected shortfall, turnover, utilization, gap-through losses, fill/rejection rates, profit concentration and return versus benchmark. Stress two cost levels and a one-bar delay. Removing the best/worst date is a diagnostic. The original losses stay in the ledger.

| Proposed outcome | Decision |
|---|---|
| Invalid | Rebuild evidence when clocks, prices, coverage, parity, fills or accounting fail. Do not judge the setup. |
| Insufficient or uncertain | Continue paper collection under unchanged rules. Neither promote nor reject solely on a point estimate or lack of significance. |
| Credible harm | Quarantine a variant after robust negative evidence versus the predeclared tolerance, or immediately contain breaches of risk limits. Preserve data and identify the mechanism. |
| Eligible for prospective review | Require fresh net-positive evidence, acceptable paired effect, stress and tail limits, feasible fills and validated controls. A separate release decision is still needed. |

### Minimum future automated cases

- A higher win rate with smaller net payoff, a lower win rate with larger net payoff, all losses concentrated in one date, an added loser, inactive bots on both sides, and zero-trade periods.
- Stop and target hit in one candle, stop gaps, half days, missing QQQ, missing underlying, a stale 30-minute candle, split-adjustment revision and an early ticker halt.
- Parent and scored variant with identical R but different dollar exposure, duplicate same-root ETFs, inverse direction, pending full-cash reservation, partial fill, cancel/retry and restart.
- A manually computed reference ledger reconciled to the cent across broker simulation, book, reports and both gate trees. No outcome label may depend on a price that was unavailable at decision time.
