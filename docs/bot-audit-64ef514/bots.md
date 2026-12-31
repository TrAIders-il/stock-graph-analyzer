# Trading logic and experiments

**Priority** — Repair the execution timeline and risk accounting before touching thresholds. Keep the current identifiers as historical controls. The proposals below are paper experiments. Each uses an unchanged control, common costs, the same opportunity set and a single changed rule unless identified as a new strategy.

[Audit](README.md) · [Implementation backlog](fix-plan.md) · [Gate and sizing](gate.md)

## Leverage changes the path in both directions

The local fund-name map identified SNXX as +2× SNDK, SNDQ as −2× SNDK and NBIZ as −2× NBIS. Confirm the product, objective, effective dates and any splits when building the instrument master. Daily objectives reset. An intraday fund price should never be synthesized by multiplying the underlying's return and calling it a fill. The [SEC bulletin on leveraged and inverse funds](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-alerts/sec) explains daily reset, path dependence and amplified losses.

I measured the first touch of symmetric ±1.5% barriers from the **09:45 ET opening print** through the regular close. This is an opportunity diagnostic independent of a bot's signal. Only complete synchronized five-minute sequences from that point enter. The stock comparison reverses direction for inverse funds. Two touches on the same first bar stay ambiguous.

| Fund | Matched days | Fund touched +1.5% | Fund touched −1.5% | Both | Up first / down first / ambiguous | Stock favorable first | Median absolute tracking difference |
|---|---:|---:|---:|---:|---|---:|---:|
| SNXX | 58 | 43 | 51 | 36 | 26 / 30 / 2 | 27 | 23 bp |
| SNDQ | 58 | 50 | 43 | 35 | 29 / 28 / 1 | 31 | 65 bp |
| NBIZ | 49 | 45 | 42 | 38 | 21 / 26 / 2 | 25 | 75 bp |

Each fund reached the favorable threshold more often than its directional underlying (43 vs 37, 50 vs 46, 45 vs 42). None reached it **first** more often at the same symmetric thresholds. On SNXX, counting every high as a win gives 43/58. Requiring the upside before the downside leaves only 26 clear successes. Tracking difference is the absolute difference between the fund's open-to-close return from 09:45 and signed leverage times the matching stock return. It is neither quoted spread nor a fee. See [counts](excursions.csv) and [implementation](exposure.py).

**One idea, multiple vehicles.** Generate direction and invalidation on the underlying. Consider a long bull fund for upward signals and a long inverse fund for downward signals. Reject stale or unaligned pairs. Never multiply an already observed ETF return by its leverage. Log both legs at the same instant. Compare the stock and fund with matched maximum loss, cash limits, holding period and no-trade alternatives. Directional stock comparisons for a bearish setup are analytical unless borrow, locate and short costs are modeled.

**What deserves a retest?** In the [closed-trade subgroups](exposure.csv), inverse-fund neckline entries averaged +$4.42 over 24 trades on 19 dates, versus −$3.78 on the +2× fund and −$6.21 on stocks. The inverse interval spans −$10.02 to +$16.52. Its positive sign survives removing the best date, but the fill timing flaw applies. Early entry made about +$1.64 per trade on both fund sides before removing their best dates, then turned negative in both. Different names, dates and down-market exposure confound those comparisons. Keep the inverse neckline idea in research. Do not permanently reject it or assign it more capital.

## Current bots and the research-only setup

### Swing plans

| Bot | Actual behavior and defect | Next change and criterion |
|---|---|---|
| `bot-GO` | Immediate GO using geometry, trend, volume, momentum, crash and earnings checks. `radar_worker.py:175–187` passes sentiment and investor percentage without earnings days. Missing inputs can silently disable vetoes. Live three-day positions expire after 4.5 elapsed days. Single-day replay flattens them. | Supply point-in-time event data and an explicit unknown policy. Define “three days” by actual exchange sessions. Simulate the same entry, overnight stops, corporate actions and capital reuse across sessions. Compare net excess return with the same holding window and market exposure. |
| `bot-70` | Structurally unreachable on built plans. `explain/swing.py:1116` permits actionable only for GO or breakout-wait. `radar_worker.py:392–402` requires immediate, actionable and non-GO. Emerging logic can remove actionability. The app and replay mirror it. | Retire as dormant or create a **shadow-only** candidate that separates hard safety vetoes from softer score penalties. Enumerate the full chain from real plan builder to order. A hard veto must always block. Require at least one reachable positive fixture and measure incremental return of high-score near misses by rejection reason. Keep 70 frozen until calibration. |

The frozen probe produced 45 immediate non-GO plans, all non-actionable. Only one of 200 plans armed GO. Synthetic rules that manually set `actionable=True` can conceal an impossible state. Do not loosen the safety gate just to make the counter move.

### Gap and scored bots

| Bot | Current assumptions | Failure mode and isolated experiment |
|---|---|---|
| `bot-gap-mgd` | ≥2% regular-open gap, 09:30–09:45 range, breakout until 11:30, RVOL >1.5 or missing, stop 0.1% below range low, target 2R. EMA8, chandelier and trend changes tighten stops. | `orb.py:81–99` accepts a partial range. `indicators.relative_volume` includes the current bar in the 20-bar average and mixes intraday clocks. Require the correct three opening prints and a recent completed break. Compare RVOL against the previous 20 valid sessions at the same clock with a minimum-history flag. Isolate that change before testing a retest. Reject risk exceeding budget rather than moving the structural stop. |
| `bot-gap-score` | Copies an opened managed gap. Score below 36 skips, 36–<45 risks the $1k stake, ≥45 uses $2k. | Separate selection from size. Freeze all base signals, including rejected ones. Compare flat vs filtered at equal risk, then filtered vs tiered at equal portfolio risk. Validate derivative direction, sector staleness and historical weights. A return in R alone misses a doubled dollar loss. |
| `xfade-score` | Copies neckline entries at 43/59 tier cutoffs. The sector adjustment can move the score by up to eight points. | `sectors.live_read` resolves the underlying and sign. `scored_bots.replay_verdicts` reads the traded ticker directly. No benchmark is configured for these ETF symbols. Replay can award neutral points where the worker would not. Require the same underlying, sign, benchmark legs and cutoff in both. Use an inverse fixture where a rising sector must reduce the score. Measure paired dollars on all parent opportunities, including skipped losers and skipped winners. |
| `gfr-2r` · **backtest only** | +2% gap, partial fill that holds near prior close, reclaim of session VWAP and prior high, 2R. | Recent +$2.62 turns −$2.26 without the best date. Archive −$3.79. Test the next open after a confirmed reclaim, allow no re-entry through invalidation, and require feasible room to the first overhead level. Keep offline. |

Avoid re-running the already explored Gap-and-Go profit locks solely against the same tape. In the branch journal H21, strong versus weak score tiers were unproven. Predeclare the comparison against the parent including days when one side abstains.

### Reversal bots

`analysis/daycard.py:142–159` includes the session low among supports. `setups/reversal.py:129–138` counts supports and then that low again. One low of 100 with price 100.10 produced two votes without any external level. Fix this before comparing any “strong” variant. Cluster by price **and provenance**, count each source event once, and freeze the level before the test of that level. Separate premarket from regular lows. Current-day highs/lows and volume nodes can describe the same move.

| Bot | Present rule | Refinement to isolate |
|---|---|---|
| `rev-strong-touch` | Any trend with two support votes, gap-down guard and first touch. | Quarantine the duplicate-vote cohort. Compare independent levels only against first touch. Then test a reclaim. Count stops reached before any material favorable movement. |
| `rev-strong-vol` | Strong touch plus a stop at least 1.5 median bar ranges away, 1.5 minimum gross R:R and 11:00 deadline. | Hold the deadline and eligible events fixed. Test volatility floor alone with risk-scaled quantity. Measure net improvement after wider losses, not only stops avoided. |
| `rev-trend-confirm` | Bullish higher trend, no gap ≤−2%, reclaim ≥0.1% above support on a non-red bar. | A low far below the level can still satisfy the one-sided tag. Test bounded penetration in prior volatility units and a completed reclaim over pre-existing support. Enter on the next quote. |
| `rev-trend-vol` | Trend reclaim with the same volatility, R:R and time restrictions. | Decompose exclusions into time, risk and room. Keep as low-frequency research until the extra filter shows a paired benefit. No firing in a short sample is inconclusive. |

All four inherit a tight 0.2% buffer and a 2.5–3% aim limited by resistance. That can demand a large move relative to ordinary noise. A 0.4% initial distance on $1k is $4 before costs. With $6 costs, a flat exit costs 1.5R and a stop costs 2.5R. Report net dollars, normalized risk and actual exit distribution together. A larger nominal R target does not fix low hit probability.

### Intraday pattern bots

| Bot | Present rule and issue | Improvement to evaluate |
|---|---|---|
| `xfade-dbl-bottom` | First extension ≥3× median range, P2 in 3–18 bars within 25% of drop, neckline fill within 12 bars, 0.1% buffer and 1R. `p1 >= 6` moves the effective earliest P1 to 10:00 on a complete day despite a 09:50 setting. | Resolve first valid timestamp and warm-up. Arm the neckline only after confirmation. Separate the underlying's structure from the ETF fill. Use actual next resistance as an attainable ceiling. |
| `xfade-chop` | Same geometry, prior-bar ADX(14) <20. | A weak trend reading does not establish a tradable range. The archive was negative in every calendar bucket. Test one independent range criterion such as two prior reactions at a bounded level. Avoid sweeping ADX thresholds. |
| `xfade-early-1r` | Buys the close confirming P2 before the neckline. | Treat as anticipation. Execute at the next available quote and recheck the remaining reward to the neckline. Pair by pattern rather than timestamp. Do not count this and breakout as independent entries. |
| `sb-am-bias` | Bullish three-bar imbalance in discount, daily close above 20-day mean, midpoint entry. | The liquidity search skips nearer obstacles if they fail its R filter. Require evidence of a working order and check first obstacle before selecting a farther objective. Measure touch-without-fill rate, partial fills and same-bar stops. |
| `sb-mkt` | Adds market direction to the same resting order. | Use completed proxy information available before placing it, signed for the vehicle. Require a fresh clock. Compare every accepted and rejected parent signal. Five trades cannot settle its usefulness. |
| `lvl-52w-s2` | 252-day extreme near a round price, approach within 0.2%, stop 2% beyond the zone, trail after 1R and broken pivots. | Nominal 10R ceiling makes the target-fee test almost automatic. Use expected realizable trail payoffs and actual ETF quotes. Separate broadening record highs from failed breakouts. Run a pre-existing level rejection test. Four of five recent rows were NVDA. Removing the lone SNXX winner turns the result negative. |

### Portfolio accounts

The bundled equity files end 2026-12-22. These are short paper histories with older cost rules, different start dates and no common current-period benchmark. They contradict a blanket claim that every account lost money. They cannot establish durable excess returns.

| Account | Start · marks | Return · peak-to-trough drawdown | Specific correction |
|---|---|---|---|
| `rebound_select_50` | Oct 27 · 40 | +4.07% · −12.69% | A ≥20% deficit to SMA200 plus quiet volume and a gap is a countertrend recovery idea. Code uses strictly >2% gap. Confirm threshold boundaries, holding-day zero vs 20 and the 7.85% SPY cut. Compare 50% position cap with equal loss budgets based on two ATR plus gap stress. |
| `momentum_10` | Nov 3 · 35 | +4.49% · −15.70% | Nine-month price ranking, monthly top 10 and retained winners can drift into concentration. Compare total-return rank and a turnover buffer separately. Replace weekday month-end with last tradable exchange close. Defer missing prices rather than buying synthetic opens. |
| `momentum_3m` | Nov 13 · 28 | +6.18% · −6.93% | Fixed starting FX suppresses currency risk. `engine._catch_up_3m` and `rules.step_part` can use another market's same-date closing value to size an earlier open. Replay by UTC event time, use last available marks, local calendars, tradable FX and settlement. Reconcile one NAV per timestamp across restarts. |

`portfoliobots/engine.py:Prices.frames` forward-fills OHLCV. A missing symbol-day can appear executable and repeat volume. Separate marks from eligible fills. `missing_prices` only checks ticker membership. Reject missing actual opens, stale histories, partial universe downloads and ambiguous split adjustments. `apply_splits` treats >2% historical revisions as splits, so require an action ledger, conservation tests and a one-time event ID. Freeze historical constituents by effective date, include delistings and compare each account to a dividend-inclusive, investable benchmark in the same currency. Check monthly drawdowns, turnover, exposure and time in cash over multiple cycles.

### Historical controls

`bot-BRK`, `bot-gap-fixed`, `rev-trend-touch` and `rev-strong-confirm` are retired. Preserve exits and historical rows. Keep them out of current bot totals but include them in research lineage and historical cash reconciliation. Use fixed vs managed as an exit control and touch vs reclaim as entry controls only if their original rules can be reconstructed. `me` is manual. The research registry must identify non-live variants explicitly. Use `traders.py`, `setup_bots.LIVE_VARIANTS` and `portfoliobots.engine.BOTS` over older dashboards or narrative lists.

## Murphy interpretation

I used John J. Murphy, *Technical Analysis of the Financial Markets*, printed pp. 55, 117–121 and 399–402. Treat a support zone as a hypothesis grounded in prior reactions. Distinguish an anticipated second low from a completed reversal, look for confirmation through resistance, and weigh volume and risk against the remaining opportunity. The book's longer-horizon illustrations do not validate a five-minute rule. The intraday windows, multiples and experiments above are engineering hypotheses. They are not Murphy's numerical prescriptions.
