# Plan: sector movement as a weight on trades (H21)

Date: 2026-12-23 · Status: **revision 5: two scored paper bots built, locked period unopened**
Measurements: `baseline.py`, `structure.py`, `revision3.py`, `scores_at_entry.py`, `ab.py` in
`algolab/screens/sector_weight_2026_12_23/`

## 0. Revision 5: what was built (this overrides anything below that differs)

The owner's decision: treat the sector as a signal of about ADX's strength that grows with
the size of the move, up to 8%; leave today's bots alone; add scored versions of
`xfade-dbl-bottom` and `bot-gap-mgd` that trade $1,000 on a medium score, $2,000 on a strong
one, and never a smaller size.

| | `bot-gap-score` | `xfade-score` |
|---|---|---|
| Copies entry, stop, target, exit of | `bot-gap-mgd` | `xfade-dbl-bottom` |
| Weak: no trade | below 36 | below 43 |
| Medium: $1,000 | 36 to 44.9 | 43 to 58.9 |
| Strong: $2,000 | 45 and up | 59 and up |

- **Score** = market conditions (the swing score's own checks and weights, without the six
  that judge the swing plan's own target) + sector, -8 to +8 points.
- **Why not the app's 0-100 score as is:** it is capped at 40 whenever the swing target is
  under 3%, which hit about half of these day-trade entries.
- **Sector points** = 8 x direction x coupling x tide (`stockanalyzer/sectors.py`). They use
  the sector's move only. The "stock leads its sector" part of section 4 was left out: it
  is a different signal from the one asked for.
- **Cut-offs** are the 25th / 75th percentile of the conditions score at past entries, set
  before any trade result was looked at. The gap bot's rest on only 22 entries.
- **Point in time:** only bars closed before the entry count. The double bottom fills inside
  a bar, so that bar is left out.
- The swing score, radar signals, `bot-GO` and `bot-70` (Track S below) are **not** changed.
- The sector risk cap of section 5 is **not** built. $2,000 on several chip stocks on one
  morning is one bet: the gap twin's worst day was -$174 against -$111 for the original.

### First A/B: 60 sessions to 2026-12-22, six tickers, after 10 bps

| | Trades / days | Avg R | $ total | $ per $1,000 invested |
|---|---|---|---|---|
| `bot-gap-mgd` | 22 / 10 | -0.15 | -207 | -9.40 |
| `bot-gap-score` | 17 | -0.22 | -346 | -13.29 |
| `xfade-dbl-bottom` | 128 / 50 | -0.17 | -222 | -1.73 |
| `xfade-score` | 86 | -0.16 | -163 | -1.38 |

**No sign yet that the score picks better trades.** Double bottom: strong -0.16 R, weak
-0.17 R (p 0.38); it lost less mostly by trading less. Gaps: strong -0.30 R, weak +0.11 R
(p 0.90), on 10 days. The rank correlation of sector points with R is -0.08 and -0.36. The
cut-offs and the 8 points were not adjusted afterwards, and must not be fitted to this.

**Next judgment:** live entries after 2026-12-23 only, after 43 sessions (section 7).

## 1. In short

- **The idea:** when the sector pushes in the trade's direction, the trade scores higher;
  when it pushes against it, lower. The score then changes what the bots do.
- **Two scores are needed**, because the bots decide in two different ways:
  - **Track S, swing score** (radar signals, `bot-70`, `bot-GO`): sector becomes one more
    weighted check in the existing 0–100 score.
  - **Track D, day-trade entry score** (all intraday bots): these have no score today. Each
    trade gets one when its pattern appears, and only good scores are traded.
- **Live bots stay unchanged during the test.** What passes goes live as a **new bot next to
  the original**, so both can be compared in the app and either can be switched off.
- **Track D starts with a warning.** The double bottom on NVDA and INTC, 2020–2022 (535
  trades), made −0.002 R before costs and −0.18 R after. Raising or lowering its size can't
  fix that; choosing which trades to take might. So a cheap test on old data comes first.

## 1a. How each bot uses the score

| Bot | Decides today by | With the score |
|---|---|---|
| Radar signals | Swing score crosses 60 / 70 / 80 | Sector check moves the score, so alerts come earlier or later |
| `bot-70` | Swing score ≥ 70, plus other conditions | Same score, so trades are added and removed |
| `bot-GO` | Yes/no gates; the score isn't read | One new gate: no entry when the sector is **against** the trade. Same form as the existing MACD gate |
| `xfade-*`, `rev-*`, `lvl-52w-s2` | The pattern appears | Entry score decides: take or skip |
| `bot-gap-mgd`, `sb-*` | The pattern appears | Same, with the stock's own strength included |
| `me` (your buys) | You | The score is shown, never enforced |

### Track S: the sector check in the swing score

These trades last days, so the check looks at days, not at the move since this morning.

- **Reading:** the benchmark's 5-day move ÷ its usual 5-day move (median absolute move of the
  last 60 completed days ÷ 0.6745), own weight removed.

| State | Reading, in the trade's direction | Effect |
|---|---|---|
| With | ≥ +0.5 | Check passes |
| Against | ≤ −0.5 | Check fails |
| Neutral, or no benchmark | Between, or no data | **No check at all**; the score is exactly today's |

- **Weight: 10**, one value, fixed in advance. For comparison: valid setup 15, reward-to-risk
  12, news and analysts 6.
- With all the usual checks present, a 68 becomes **70.4** with the sector and **63.0**
  against it. A weight of 6 would only reach 69.5 and 64.9.
- **Why no "n/a" row:** the score counts a missing check at half weight, so an n/a row would
  drag every stock without a benchmark from 68 to 65.4.
- **The direction isn't obvious.** The code records that trend alignment was *anti*-predictive
  in the swing backtest: buying low beat buying with the trend. A strong sector may turn out
  to be a poor time to enter, and the test must be able to say so.

### Track D: the entry score for day trades

**Entry score = 50 + half the sector score of §4**, so it runs 0–100 like the swing score:
50 is neutral, higher means the sector supports the trade.

| Entry score | Setup without its own edge | Setup that already earns |
|---|---|---|
| Strong (top quarter) | Trade, 1x | Trade, 1.5x |
| Middle | **Skip** | Trade, 1x |
| Weak (bottom quarter) | Skip | 0.5x, or skip |
| No score | Skip | Trade, 1x |

A setup "earns" when its average is above 0 after costs, with the interval clear of 0. None
of the day setups has shown that yet, so the first column applies to all of them for now.

The two scores are never added together: one is about days, the other about the next hours.
The swing score at each day trade's entry is recorded, to test later whether it helps there.

### Going live, only after a pass

| Track | New bot | Next to |
|---|---|---|
| S | `bot-70-sec`, `bot-GO-sec` | `bot-70`, `bot-GO` |
| D | `<setup>-sec`, e.g. `xfade-sec` | The original setup bot |

Radar signals can't run twice for you, so they keep today's score and show the sector's
effect beside it: `68 (70 with sector)`. Switching the alerts over is a separate decision.

## 2. Second review: what the evidence says

| Point | Relevant? | Evidence | Decision |
|---|---|---|---|
| 1.1 Daily beta on intraday moves | **Partly** | The beta itself hardly matters: next-day error 1.133% daily vs 1.123% 5-minute (NVDA), 0.774% vs 0.773% (INTC). The *gate* does: INTC falls below 25% on 27% of days with daily data, 7% with 5-minute. The double bottom never uses beta (wL = 0), only coupling | 5-minute returns for beta, R² and coupling. No second model to choose from |
| 1.2 Cap allows 3 + 3 | **Yes** | True as written. In the six-stock test all trades are long, so it couldn't happen there; it could with SNXX + SNDQ | One gross cap over both directions |
| 1.2 One unit isn't equal risk | **Yes** | Every bot trade uses a fixed $1,000 (`virtualbook.STAKE_USD`), while planned loss runs from $4 to $27 (5–95%) | Cap in planned dollar loss |
| 1.3 Compare with today's app | **Yes** | In dollars, a $30 cap would bind on 12 of 49 days even at today's sizes, so the cap isn't neutral | A2 − A reported; the candidate must also beat A |
| 2.1 L denominator | **Yes** | It was undefined | Formula in §4 |
| 2.2 Jump at 25% | **Yes, small** | INTC sits at 25–35% on 8% of days, NVDA on 0% | Linear taper from 25% to 35% |
| 2.3 E2 specification | **Yes** | It was undefined | Specified in §6 |
| 3 Bootstrap steps, power | **Yes; days are independent enough** | Day-to-day correlation of results −0.06 to 0.00 at lags 1–5. Sharing sizes over 5-day blocks barely changes the error (0.0093 vs 0.0088) | Steps in §8; power recalculated |
| 3 Forward stage's role | **Yes** | About 26 tailwind trades in 43 sessions | Operational check only |
| 4 40 vs 60 sessions | **Yes** | Same error (0.66%) | 40 because it needs less history and adapts sooner, not because it is better |
| 4 QQQ own weight | **Yes, and it corrects revision 2** | Removing it raises the sector's share (§3) | Removed everywhere |
| 4 $3 fee | **Already sourced** | `costs.py`: `ACCOUNT_FEE = 3.0`, your $1.50 + $1.50. The bot tests use 10 bps for spread and slippage | Both reported |
| 4 Short trades slipping in | **Can't happen today** | The `Trade` table has no side column; P&L is always exit − entry | Any non-long input raises an error |

## 3. Benchmarks

NVDA, AMD, MU, INTC, SNDK against SOXX; NBIS against the average percentage return of CRWV
and IREN (both required). 5-minute movement explained, 60 sessions to 2026-12-22, the
stock's own weight removed from **both** funds:

| Ticker | QQQ alone | QQQ + sector | Added |
|---|--:|--:|--:|
| NVDA | 49% | 54% | +5 |
| AMD | 58% | 70% | +11 |
| MU | 59% | 70% | +11 |
| INTC | 61% | 71% | +9 |
| SNDK | 56% | 63% | +7 |
| NBIS (peers) | 50% | 76% | +26 |

**Correction:** revision 2 said the sector adds only +1 for NVDA and +6 for AMD and MU. QQQ
still contained those stocks, which flattered it. The sector does carry some information of
its own, though most of its movement is shared with the market.

- Own weight: benchmark return = (fund − w × stock) ÷ (1 − w), everywhere. Weights come from
  each fund's top 10; a stock outside it counts as 0. Repeated with w = 0 and w doubled.
- SOXX is the default (less NVDA than SMH); the final result is repeated with SMH, and for
  NBIS with each peer alone.

## 4. The score

**Eligibility.** No score, reason recorded, when: `missing` (stock or any benchmark part),
`stale` (last benchmark bar closed > 10 minutes before the decision), `too_early` (no
completed bar since 09:30, so every pre-market entry), `short_history` (under 60 sessions),
`uncoupled` (R² ≤ 25% or negative correlation).

**Definitions.** For session *j* and clock time *t*:

| Symbol | Definition |
|---|---|
| r(j,t) | Move from the 09:30 open to the last completed bar at *t* |
| beta(j), corr(j) | Least squares with intercept on 5-minute returns within sessions, pooled over the 60 sessions **before** *j* |
| c(j) | corr(j) × min(1, (R² − 25%) ÷ 10%) |
| G(j,t) | r_stock(j,t) − beta(j) × r_bench(j,t). Each past session uses **its own** beta(j) |
| scale(x, j, t) | max(0.2%, median of the last 40 sessions' \|x\| at *t* ÷ 0.6745), sessions before *j* only |
| **T** | clip(r_bench ÷ scale(r_bench) ÷ 1.5, ±1) |
| **L** | clip(G ÷ scale(G) ÷ 1.5, ±1) |
| d | Position side × instrument exposure (−1 for an inverse ETF) |

**Score = 100 × d × (wT × c × T + wL × L)**

| Family | wT | wL |
|---|--:|--:|
| Bounce / fade: `xfade-*`, `rev-*`, `lvl-52w-s2` | 1.0 | 0 |
| Momentum: `bot-gap-mgd`, `sb-*` | 0.6 | 0.4 |

The weights are reasoned, not fitted. The decisive test covers the tide T alone; L is only
recorded. This score is for track D only; the swing bots use the check in §1a.

**Groups.** Tailwind ("strong" in §1a) = above the 75th percentile of development scores, headwind = below the
25th, per family, each ticker weighted equally, then frozen.

**Timing.** Only bars closed by the decision time count. An order filled *during* a bar
(`xfade-*`, `sb-*`, `lvl-*`) is decided at that bar's **start**; a close-confirmed entry at
its close; a live trade at its recorded open time. Fills are the same in every arm.
Repeated with the score one bar older as a delay check.

## 5. Sector risk cap

- **Unit:** planned dollar loss = size × $1,000 × (entry − stop) ÷ entry, from the
  instrument actually traded, so a 2x ETF counts at its own risk.
- **Rule:** open planned loss in one sector, **both directions added together**, stays at or
  under **$45** per $1,000 stake. A new trade is cut to the room left, possibly to zero.
  Entry order decides, and a closed trade frees its room.
- **Why $45:** today's setups stay under it on 90% of days (seen period, five chip stocks,
  setup bots only). Chosen from exposure, never from results.

One gross limit replaces separate directional ones: it already bounds both, with one number
less to tune.

## 6. Arms (track D)

| Arm | Rule | Cap | Role |
|---|---|:-:|---|
| **A** | As today | No | The current application |
| **A2** | As today | Yes | Isolates the cap: A2 − A |
| **F2** | **Strong entry scores only**, normal size | Yes | **Primary, production candidate** |
| C2 | 0.5x / 1x / 1.5x | Yes | Secondary: the sizing idea |
| D2 | F2 with QQQ as benchmark | Yes | Is it just the market? |
| E2 | F2 on the sector's own part | Yes | Diagnostic |

F2 skips trades with no score. A skipped trade uses up that bot's entry for the day, so
every arm is computable from A. Variants of one idea count once. ETF trades are reported
apart, never pooled with their stock.

**E2 in full:** on 5-minute returns of the 60 sessions before *j*, with intercept, regress the
benchmark on QQQ, own weights removed from both. The residual move since 09:30 is r_bench −
b × r_QQQ, and the stock is treated the same way. T, L, c and scales are then computed on
residuals exactly as in §4. Coefficients update once per session, before the open.

## 7. Data

| Part | Period | Use |
|---|---|---|
| Development | 2020-01 → 2022-12: NVDA, INTC, AMD, MU | Stage 0, thresholds, code checks |
| **Locked** | 2023-01 → 2026-06-30, all six once they have history | Opened once, only if stage 0 passes |
| Seen | 2026-07-01 → 2026-12-22 | Exploratory replay of your "last two months" |
| Forward | 43 sessions from the first session after the rules are frozen | Your "next two months" |

Already looked at: the double bottom's results on NVDA and INTC in development, without any
sector reading; and yearly SOXL R² for three tickers in the locked period.

**Archive prices are split-adjusted**, so the harness's flat $0.02 per share is wrong on old
bars (0.22 R per NVDA trade, at a median adjusted price of $15). History uses **10 bps**, and
is repeated at 5 bps.

## 8. Evaluation

**Main numbers:** F2's average net R, and F2 − A2. For arms with sizes: `sum(size × net R) ÷
sum(size)`. Dollar P&L is reported beside it, because fixed stakes risk unequal amounts.

**Bootstrap:**
1. Order all trading days in the period, including days without trades.
2. Draw overlapping blocks of 5 consecutive days with replacement, to the original length.
3. Keep every trade, ticker and family of a drawn day.
4. Use the same drawn days for every arm.
5. Recompute each arm and the differences; 5,000 times.

90% intervals, repeated with blocks of 10 and 20.

### What can be detected (80% power, 5% one-sided, same-day clustering included)

| Test | Trades (estimate) | Smallest effect |
|---|--:|--:|
| Stage 0: tailwind average | ~270 | ±0.07 R standard error |
| Locked: F2 average above zero | ~360 | +0.15 R net |
| Locked: C2 − A2 | ~1,450 | +0.023 to +0.026 R |
| Forward: tailwind average | ~26 | ±0.23 R standard error |

These are recalculated with all four development tickers before anything is frozen.

### Decision rules

| Stage | Pass | Otherwise |
|---|---|---|
| **0. Viability** (development) | Tailwind trades average **above 0 net of 10 bps**, and more than headwind trades | **Stop for the double bottom.** Locked data stays closed. Keep the display only |
| **1. Validation** (locked, once) | F2 above 0 *and* above A2, intervals clear of 0 at all block lengths; both halves; without the best day; one bar older | Stop, record in "Ruled out" |
| **2. Market check** | F2 beats D2, interval clear of 0 | Use the QQQ version, as its own hypothesis next to H16 |
| **3. Against today's app** | F2 beats A, interval clear of 0; drawdown and worst five days no worse than A at equal total risk | Not a candidate |
| **4. Forward** | Scores match a hand check, coverage as expected, average no more than two standard errors below validation | Find the cause before going further |
| **5. Live** | All above and your approval | Paper bots only, own `[ALGO]` PR |

- **Stage 0 is strict on purpose.** If the sector told us nothing, tailwind trades would
  average about −0.18 R and pass by luck less than 1% of the time. A true +0.15 R would
  pass about 98% of the time.
- **Locked history is the statistical evidence.** The forward stage only catches bugs and
  clear deterioration; a good forward result proves nothing on its own.
- **C2 can't go live on a family whose own average is below zero.**
- Families are judged separately. Momentum and level fade trade too rarely (13 and 4 trades
  in 60 sessions): collect only. Reversal depends on whether it can be replayed on the archive.

**Also reported, never used to choose:** net P&L, drawdown, worst five days, profit factor,
open risk, turnover; score distribution, n/a counts by reason; splits by ticker, bull / bear,
volatility and earnings days; the $3-fee account view.

## 8a. Evaluating track S

| Arm | Rule |
|---|---|
| S0 | Today's score and gates |
| S1 | Score with the sector check: radar signals and `bot-70` |
| S2 | `bot-GO` with the sector gate |
| S3 | S1 and S2 with QQQ instead of the sector |

Only trades where the arms **disagree** carry information: signals the sector added and
signals it removed.

- **History:** the app's own view rebuilt day by day on the six tickers, 2020–2022 for
  development and the locked period for the one validation. Every day is used. The existing
  `backtest.py` picks its dates by what happened *next* (big rallies and drops), which suits
  a health check but not this.
- **Known gaps:** past news, analyst and fundamental readings aren't available, so those
  checks are left out in every arm.
- **Forward:** a separate read-only recorder saves both scores for each radar ticker once per
  completed 5 minutes. Added trades never happen in the book, so their result is simulated
  from bars with the same entry, stop and target rules.
- **Counting:** H2 bars re-weighting below about 100 separate ideas. One ticker's signals
  within the 3-day holding period count as one idea. If history gives fewer than 100
  disagreements, track S stays collect-only.
- **Pass:** added signals average above 0 net **and** beat the removed ones, interval clear of
  0 in the locked period, and S1 beats S3. `bot-GO` passes separately: the trades its gate
  removes must average below the ones it keeps, interval clear of 0.

## 9. Work packages

| # | What | Bot decisions change? | Done when |
|---|---|:-:|---|
| 1 | Merge the bar archive (PR 57); add AMD, MU, QQQ, SOXX | No | Development years complete |
| 2 | `stockanalyzer/sectors.py`: eligibility, score, groups, cap; pure functions | No | Tests pass |
| 3 | Commit definitions and the stage 0 rule | No | Commit predates the run |
| 4 | **Stage 0 for track D, and the count of disagreements for track S** | No | Go or stop, per track |
| 5 | *If go:* SMH, NBIS, CRWV, IREN; all arms; bootstrap; `PREREGISTRATION.md`, H21 in `LEARNINGS.md` | No | Committed before opening |
| 6 | *If go:* open the locked period once | No | Decision recorded |
| 7 | *If go:* swing score recorder, weekly forward ledger | No | One week matches a hand check |
| 8 | Display line `AMD +2.4% · SOXX +1.2% · vs sector +0.9%` | No | Useful whatever stage 0 says |
| 9 | New `-sec` bots and cap | **Yes, `[ALGO]`** | §8 passed, your approval |

Packages 1–8 go through `algo-gate`; BLOCKED makes that PR `[ALGO]`.

**Tests**
- *Timing:* changing the fill bar or later bars doesn't change an in-bar order's score.
- *Past only:* changing session *j* doesn't change beta(j), c(j) or any scale(j).
- *Gate and taper:* R² of 15% gives no score, never +40; the score is continuous at 25%.
- *Direction:* four combinations of side and exposure; SNXX and SNDQ resolve to SNDK with
  opposite signs; an unknown side raises.
- *Own weight:* absent from SOXX and QQQ in every term.
- *Basket:* a missing peer gives `missing`; share price doesn't change its weight.
- *Cap:* opposite directions add up; dollars come from the traded instrument; room is freed.
- *Arms:* with the filter off, F2 equals A2; with the cap off, A2 equals A.
- *Swing score:* with the sector neutral or unknown, score and checks are identical to today's;
  a 68 gives 70.4 and 63.0 in the worked case.
- *Sessions:* early closes and pre-market entries.

## 10. What this evidence does and doesn't say about the live bots

- It covers `xfade-dbl-bottom` on **two plain stocks**, 2020–2022, in 5-minute simulation.
- H8 claims its edge on **2x single-stock ETFs** (+0.19 R, 82 trades, 2026). Those risk about
  twice as much per dollar, so the same cost weighs half as much in R. H8 isn't refuted, but
  zero edge before costs on 535 trades is a serious warning for it.
- `xfade-chop` (H15) wasn't measured here.
- H8 and H15 keep their own registered rules. Nothing here switches a bot off.

## 11. Next step

Packages 1–4 for both tracks, then stop and report. The tracks pass or fail separately.
