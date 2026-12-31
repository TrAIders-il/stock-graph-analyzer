# Trade bot audit · devel 64ef514

**Start with the [Opus implementation review and next cycle](next-cycle.md).** It covers the newer work at `e9cbcaa` and the follow-up corrections. The [answer to it](next-cycle-response.md) judges each point and adds fixes. The [gate evidence report](gate-evidence-report.md) is the newest step and holds the current handoff. Its code has not been run yet. The [previous review](astra-opus-review.md) and [checkpoint](checkpoint.md) document earlier states. The rest of this page covers the original commit.

**Decision for funded use — hold.** Several entries earn too little before costs to cover even the fixed fee. Other apparent winners depend on a single day or a price that could have traded before the signal was known. Keep the inverse-ETF neckline idea in paper research. Do not increase the stake, relax the safety filters or select targets to make the backtest pass. These are modeled results, with no reconciliation to current brokerage statements.

| Read next | Contents |
|---|---|
| [Implemented gate changes and measurement contract](gate.md) | Net dollars, stop risk, break-even, share sizing, statistical decisions and remaining limits |
| [Bot-by-bot review](bots.md) | 15 current bot IDs, three portfolio accounts, one research variant and four retired controls. Murphy-based hypotheses, ETF comparisons, targets and experiments |
| [Prioritized repairs](fix-plan.md) | Source locations, reproducible counterexamples and acceptance tests for clocks, fills, portfolio risk and account safety |
| [Portable patch](gate-math.patch) | Nine changed or added files, including focused tests and a research log. Applies to the reviewed commit |

## What changed

Reviewed `origin/devel` at `64ef5143b9f136f10bf2082de34f3dc10213f3e0`, the newest development tip found. The changes are local ([status](checkpoint.md)) in the separate worktree `AI-gate-review-64ef514` on `review/gate-math-64ef514`. The original feature checkout retains its existing edits. No switches, live orders, account limits or deployments were changed.

The candidate reconstructs unfinished 30-minute candles from observable prints, retains initial stop and stake, reprices both comparison sides in dollars and R, and flags invalid or incomplete comparisons. In confirmed mode, inconclusive changes can receive **HOLD** for investigation. A fall in win rate can prompt review even when net economics improve. A gate PASS cannot certify positive expectancy. The cost model uses traded ETF prices directly. The sizing function is for research only.

**Still blocking a realistic result** — fix when orders become executable, gaps through stops, same-bar trailing stops, missing ETF references, duplicate support votes and common account cash and loss limits. A realized-loss probe went from −$40 to $0 after reopening one share. The reviewed broker router is disconnected from the radar. Repair that accounting before connecting it. Preserve cash history and rerun the controls on the corrected engine before tuning any rule.

## Where the money goes

All tables below describe the **original commit**. Dollar columns are means per closed simulated trade at a $1,000 fractional stake. Gross uses the harness price R times original risk. Some exits are rounded by the harness. Fee-only subtracts $5 per round trip. Net also subtracts `max($0.02, 0.001 × entry)` per share once. This is a proxy until quotes and fills are reconciled. No tax, funding, borrow, order queue or concurrent capital constraints are modeled. Multiple variants can trade the same event.

### Recent setups · October 1 to December 24, 2026

| Setup | Fills / dates | Gross $ | Fee-only $ | Net $ | Net $ excluding best date |
|---|---:|---:|---:|---:|---:|
| Early 1R | 50 / 25 | 5.63 | 0.63 | −0.42 | −1.58 |
| Double bottom neckline | 93 / 38 | 3.08 | −1.92 | −2.95 | −6.20 |
| Chop filter | 24 / 16 | −2.46 | −7.46 | −8.48 | −11.51 |
| Morning imbalance | 26 / 24 | −1.69 | −6.69 | −7.71 | −9.37 |
| Market-filtered imbalance | 5 / 5 | −2.65 | −7.65 | −8.71 | −16.26 |
| 52-week level | 5 / 5 | 16.49 | 11.49 | 10.49 | −5.64 |
| Gap reclaim 2R, offline | 22 / 18 | 8.62 | 3.62 | 2.62 | −2.26 |

**A 56% win rate still lost money.** Early 1R earned $5.63 gross, spent about $6.06 and lost $0.42 per fill using unrounded values. Its interval was −$9.82 to +$7.58. Doubling execution drag produced −$1.48. At a $300 whole-share cap, just 2 of 50 early and 6 of 93 neckline trades still met the target-fee requirement. Resizing changes which signals can be taken.

The [closed sample](closed.csv) has 225 outcomes. [Raw counts](recent.csv) include two unresolved NBIZ entries at 15:55 on November 17. No flat exit was assumed in the closed sample. The [linked-asset exclusion](linked.csv) removed 25 rows and lowered early and neckline means to −$1.15 and −$4.25. Early and neckline overlapped on 38 ticker-days. See [eligibility and overlap](eligibility.txt). Do not add these bot results into a portfolio.

### Longer screen · January 2020 to December 21, 2026

| Strategy | Fills / dates | Gross $ | Net $ | Exploratory 95% interval $ | Delayed fills / net $ |
|---|---:|---:|---:|---:|---:|
| Neckline | 407 / 356 | 1.23 | −5.06 | −7.48 to −2.59 | 339 / −5.19 |
| Early 1R | 186 / 161 | 1.79 | −4.46 | −8.06 to −0.80 | 178 / −4.59 |
| Chop | 92 / 86 | −1.06 | −7.38 | −11.93 to −3.07 | 77 / −8.23 |
| Gap reclaim 2R | 106 / 99 | 2.40 | −3.79 | −9.50 to +2.07 | 106 / −3.66 |

**Timing changes the interpretation.** 183 of 407 neckline fills used the very bar needed to confirm the second low. An order placed after that confirmation cannot capture an earlier breakout on the same bar. The delayed column buys at the next open only if geometry and fees still work, keeps the original target and stop, and models adverse through-stop opens. The eligible sets differ. This is a sensitivity check. The [archive table](archive.csv) includes year, ticker, rejected candidates and stress results. SOXL accounts for 275 of the 407 neckline fills.

A separate [confirmation experiment](confirmation.csv) required a close above resistance and the next open above it, with a fresh 1R target from that fill and a stop below the base. It averaged −$6.43 across 440 trades. Requiring breakout volume above the median of up to 12 prior bars gave −$4.29 over 164. [Yearly breakdown](confirmation-by-year.txt). Neither variant cleared costs. These experiments share data with the original screen.

### Leveraged fund decision

More opportunities to reach a percentage target were real in this sample. The order of touches mattered more. From 09:45 ET, SNXX touched +1.5% on 43 of 58 matched sessions versus 37 for SNDK. It also touched −1.5% on 51. Upside came first on 26 days, downside on 30 and two were ambiguous. [Fund and stock counts](excursions.csv).

The [inverse-fund neckline subgroup](exposure.csv) averaged +$4.42 on 24 trades across 19 dates, with an interval of −$10.02 to +$16.52. It merits a prospective comparison with corrected timing. Freeze the underlying trigger and invalidation, match maximum loss across vehicles, and use contemporaneous fund quotes, fees, spread and slippage. Record skipped signals. A larger price range alone cannot establish profitable direction.

## Evidence quality and verification

- The [defect probes](checks.txt) reproduced a baseline history PASS on errors and empty rows, a two-date “better” result at p ≈ 0.49, duplicate support, missing costs, invalid stop geometry and the realized-loss reset. The frozen probe built 200 plans. The reported 75% win rate is over 32 trades from an outcome-selected case set. Keep it for regression coverage only.
- [Coverage](coverage.csv) includes 53,110 five-minute observations in the inspected window. 43,903 had an available but unfinished half-hour and 43,653 of those differed in closing price. These are input discrepancies, not counts of altered decisions.
- The [five-session replay](smoke.txt) covered December 18 and 21–24 across 12 symbols, with zero reported errors or parity differences. [Book rows](smoke-trades.csv) include six scored double bottoms on three dates totaling +$75.09 under old booking. Two gap variants lost $8.06 each on one shared event. That window checks plumbing only.
- The original checkout snapshot passed 397 focused trading tests and 69 separately run broker and session checks. Full-suite attempts were interrupted or encountered Windows shell/deployment issues. PostgreSQL coverage remains unverified. The revised worktree passed **97 focused tests** and the changed Python code passed Ruff. No fresh full paired release gate or sealed holdout has been completed.

## Reproduce offline

Use a disposable extraction of the exact base commit and the project's Python environment. The scripts write CSV and JSON to the current directory. Set `$audit` to this folder, `$hist` to the trusted local `.local/replay-ab/hist/2026-12-27` bundle from the `gap-go-lock` worktree, and `$db` to the local `.local/bar_archive.db`. Only load trusted pickle files. Input snapshots are not redistributed.

```powershell
python scripts/algo_probe.py --root . --out probe.json
python "$audit/check.py" $hist
python "$audit/measure.py" recent $hist
python "$audit/reconcile.py" $hist
python "$audit/exposure.py" $hist
python "$audit/sample.py" $hist
python "$audit/measure.py" archive $db
python "$audit/confirmation.py" $db
```

The recent harness used 60 sessions on AMD, INTC, MU, NBIS, NBIZ, NVDA, PLTR, SMCI, SNDK, SNDQ, SNXX and TSLA with QQQ and cached inverse signs. It considered all day indices including the first, unlike standard replay. It inherited the original missing underlying references. Bundle hashes are in the coverage and smoke files. The archive SHA-256 was `4A808E78E17BB8EBC717D9564C742C5BC00786697AAA7B3F5F443E95A7157F8B`. The screen required sufficient regular bars on the day and previous available session, giving 5,662 ticker-days across INTC (1,744), NVDA (1,746), SOXL (1,718) and SNDK (454). It used raw volume, previous available closes, prefix verification of candidates and at least one later bar. Missing sessions, revisions and corporate actions remain possible.

The intervals here resample active dates together with all their trades, 5,000 draws with seed 514, dividing total resampled net dollars by total fills. They omit serial dependence, strategy selection and multiple-testing corrections. They answer a different question from the candidate gate's paired five-session block intervals on dollars per session including quiet dates. No historical sample here is a fresh holdout.

For the changed code, use the existing review worktree or apply the patch once to a clean copy of `64ef514`. Focused verification command used in the review worktree follows.

```powershell
python -m pytest -q tests/test_algo_economics.py tests/test_algo_gate.py tests/test_algo_replay_ab.py tests/test_asof.py tests/test_scored_bots.py tests/test_replay_scan.py
```
