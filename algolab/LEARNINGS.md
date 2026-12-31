# Algorithm Learnings — running journal

> **READ THIS FILE BEFORE CHANGING THE ALGORITHM.** Its whole purpose is to stop
> us re-deriving the same wrong conclusions session after session. If you are
> about to "fix" a setup or re-weight a check, first check whether it's already
> in **Ruled out / do not repeat** or **Open hypotheses** below. After you change
> anything, add a dated entry.

How to use this file:
1. Run `python algolab/analyze.py` to get the current per-bot + idea-level report.
2. Read **Ruled out** and **Open hypotheses** here before forming a theory.
3. Make at most one or two changes; record them under a new dated entry with the
   reasoning and how you'll know if it worked.
4. Challenge a prior entry if new data contradicts it — don't silently overwrite;
   add a new entry that supersedes it and say so.

---

## Standing guardrails (the meta-lessons)

- **Sample size honesty.** As of 2026-06-18 the book had 28 closed trades. A
  60.7% win rate at n=28 is statistically indistinguishable from a coin flip
  (binomial p≈0.35). **Do not re-weight the score or kill a setup on a single
  session's data.** Rough target: ~100+ *independent* closed ideas before any
  sub-group claim (per-setup, per-band, per-check) is actionable.
- **Independence > raw count.** The book copies one plan across bot-GO / bot-70 /
  bot-BRK / me, so N rows ≠ N independent bets. Always judge the *algorithm* on
  the **idea-level** view (`algorithm_correctness`, deduped by `idea_id`), and
  use the per-bot view only to ask "which *rule* earns its place."
- **Don't fish across all the checks.** There are ~22 swing-checks. If you test
  all of them for an "edge" after the fact, one will look significant by chance.
  Pre-register the 2–3 you actually want to test before looking.
- **Definitional ≠ predictive.** "target_hit = 100% win, stop_hit = 0% win" is
  true by construction (the exit sets the price). It proves the exit plumbing
  works; it says nothing about entry quality. The only outcome-bearing exit
  bucket is `expired`.
- **Confounds: same ticker, same day.** Before blaming a setup, check whether all
  its losses are one ticker on one tape (e.g. AMD/INTC stopping together on a
  down day). One correlated event is n≈1, not n=several.

---

## Ruled out / do not repeat

These looked like signal on 2026-06-18 and were checked — **do not act on them
again without materially more data:**

- ❌ **"Score <60 wins the most (73%)."** Noise. Fisher p≈0.44 vs the 60+ band;
  band boundaries are arbitrary; one flipped trade moves it ~9pts. There is *no*
  evidence low scores beat high scores — most likely the scorer is simply
  uncorrelated with outcome at this n.
- ❌ **"The 80+ score band is 0/2, so high scores lose."** It's **n=1**. Both rows
  were the *same NOK "Pullback to 20-EMA" idea* (identical entry/stop/target
  14.93/13.70/16.95), taken by bot-GO and me — one cohort. The idea-level view
  correctly shows 80+ as a single idea.
- ❌ **"Momentum/gap setup is broken (0/3)."** Date confound. All three (AMD ×2,
  INTC ×1) opened 2026-06-15 and stopped 2026-06-16; other trades *won* that same
  day. It's one down-tape event across two tickers, not three independent setup
  failures. Needs Momentum/gap trades on other days to actually test.
- ❌ **Per-check "edges" from 2026-06-18.** Computed on cells of 4–8 trades from
  only 13 swing-checked trades across 7 tickers. The lone nominally-significant
  one ("Engine bias agrees", p≈0.035, and *anti*-predictive) does not survive
  multiple-comparison correction. Treat all as hypotheses, not facts.
- ❌ **"Speed up the radar by fetching fewer timeframes."** Tempting every time
  the UI feels slow — and it is an *algorithm* change wearing a performance
  costume. `build_verdict` normalizes by the weight of the timeframes actually
  **present** (`aggregate.py`, `weighted_sum / weight_total`), so dropping 6M/YTD/
  1Y/5Y silently re-weights the investor score, which flows into
  `_radar_plan` → `context={"investor_pct": …}` → plan score → bot entries → the
  book. Any "perf fix" that changes which timeframes reach `build_verdict` must be
  treated as a scoring change and measured as one. (The long frames are cached on
  disk for 6–24h anyway, so they are rarely the actual cost — measure first.)
- ❌ **A wider reversal stop (0.5% / 1.0% under support instead of 0.2%)** —
  2026-11-02, rev-strong-touch + knife guard, latest 40 sessions x 12 tickers: wins
  more often (21–25% vs 18%) but loses more per trade (net −0.28 / −0.31 R vs +0.07).
  The reversal losses are real knives, not noise stop-outs.
- ❌ **Retired reversal variants `rev-trend-touch` and `rev-strong-confirm`** (2026-11-02):
  0% win Sep–Oct for trend-touch (−11.8 R over both windows), sign flips by regime for
  strong-confirm. Don't bring them back without a new spec.
- ❌ **Failed-breakdown, second-chance retest and resistance→support longs on
  2x single-stock ETFs (5-min, as specced 2026-10-25).** Negative in the 40-session
  screen *and* the 20-session holdout, across opposite regimes: failed breakdown
  −0.40R net over 155 trades / 105 underlying-days, second chance −0.30R / 92,
  resistance→support −0.29R / 38. Re-test only with a materially different spec
  (e.g. 1-min bars), not by nudging thresholds on the same data.

- ❌ **Bull flag on 5-min bars (Murphy ch. 6), as specced 2026-11-29**: pole top =
  session high between 09:40 and 14:00, pole ≥ 3× the median bar range within 6
  bars, flag of 3–12 bars retracing ≤ 50%, buy-stop at the pole top 10:00–14:30,
  stop under the flag low, target the measured move or 2R. 18 tech tickers, latest
  40 sessions: −0.15 / −0.20 R per trade (101 trades / 30 days), *worse* than
  random entries on the same ticker-days (null +0.27 R, p = 1.0); holdout +0.07 R
  (69 / 17); the real-history A/B −9.4 R per variant on SNXX/SNDQ/NBIZ/NBIS. Not
  added. Re-test only with a materially different spec (e.g. a volume-confirmed
  pole once a same-slot volume baseline exists), not by nudging these thresholds.

---

## Open hypotheses (test as data accumulates)

| # | Hypothesis | Evidence so far | Status | How to confirm/kill |
|---|---|---|---|---|
| H1 | **Daily MACD against the entry predicts losers.** | Losers avg macd_hist −0.124 vs winners +0.021; "MACD above signal" split W50%/L0% on 6M & 1Y. Directionally clean, not yet significant (p≈0.11). | **Acted (refined):** shipped as a GO veto 2026-06-18. ⚠️ First cut (raw MACD<signal) over-suppressed healthy buy-the-dips — a normal pullback rolls MACD under signal even in an uptrend. **Refined** to: veto only when the daily MACD *histogram* is on the wrong side **AND still deteriorating** (last bar worse than prior). A stabilizing dip passes; a falling knife is blocked. | Compare GO win-rate before/after; confirm it still lets with-trend "Support test"/"Pullback" GOs through (H3). |
| H2 | **The high-conviction layer is mis-calibrated (inverted).** 80+ score, high R:R, "engine bias agrees", "A-grade confluence" clustered on losers; snap_rr anti-predictive (winners R:R 1.38 vs losers 1.72; the 1.5–2.0 R:R band was worst). | Consistent across cuts, none significant. | **Watch only.** Do NOT re-weight yet. | When n≥100 ideas, split win-rate by score band and by R:R band; re-weight only if the inversion holds. |
| H3 | **"Support test (uptrend)" is the real edge; with-trend > counter-trend.** | Support-test 6/6; Breakout(volume) 6/8; counter-trend Pullback/Momentum poor. | Watch only (n too small). | Track idea-level win-rate per setup over time. |
| H4 | **The throwback/breakout model doesn't beat immediate entries.** | breakout_wait 9/15 (60%) vs immediate 8/13 (62%), but immediate captured ~2× profit/trade. | Watch only. | Compare idea-level avg_pnl breakout_wait vs immediate at larger n. |
| H5 | **Active exit management beats a fixed stop/target** on identical Gap-and-Go entries. | None yet — instrumentation shipped 2026-06-21. | **Collecting.** Do NOT conclude until pairs accumulate. | `store.managed_vs_fixed()`: pair `bot-gap-mgd` vs `bot-gap-fixed` by `cohort_id`; positive mean Δ at n≥~30 pairs = management earns its place. |
| H8 | **Extension-fade double bottom (`xfade-dbl-bottom`) has a small edge on 2x single-stock ETFs** — and it pays on whichever leg of the pair is trending up. | 2026-10-25: 60 sessions, 82 trades / 48 dates, +0.19R net, positive in both windows and both halves, beats a random-entry null (p=0.005). Cluster t vs zero 1.7: not significant. Leg split is post-hoc. | **Collecting**: live bot `xfade-dbl-bottom` since 2026-11-25 (collects data; has not passed the rule). | Re-run the harness on *new* sessions only. Keep if avg net R > 0 at ≥ 100 distinct dates and still > 0 without the best date; kill if ≤ 0 there. A daily-bias filter is a new variant, pre-registered before it's run. |
| H9 | **ICT Silver Bullet, long mirror (`sb-am-bias`)** has an edge. | 2026-10-25: 12 trades in 60 sessions, +0.78R net, null p=0.045. n is an anecdote. | **Collecting**: live bot `sb-am-bias` since 2026-11-25 (collects data; has not passed the rule). | Same keep/kill rule as H8 at ≥ 50 distinct dates. To accrue faster, add tickers, chosen before running. |
| H15 | **The double bottom earns only in a range** (5-min ADX(14) < 20). | 2026-11-10, in-sample split: ADX < 20 +0.22 R (73 trades / 42 dates, both halves > 0); 20–30 −0.01 R; ≥ 30 −0.02 R. | **Collecting**: variant `xfade-chop`, live bot since 2026-11-25. | Sessions after 2026-10-30 only: > 0 at ≥ 100 dates and without the best date (H8's rule). |
| H16 | **Momentum entries need the market on their side**: Silver Bullet when QQQ is on the trade's side of its open. | 2026-11-10, in-sample split on the median of 8 peers: `sb-am-bias` +0.87 R (21) vs +0.18 R (26); `bot-gap-fixed` +0.14 vs −0.09. QQQ replaces the peer median in the variant (spec set before the first run). | **Collecting**: variant `sb-mkt`, live bot since 2026-11-25. | Sessions after 2026-10-30: > 0 at ≥ 50 dates (H9's rule). |
| H18 | **Reversal stops sit inside the noise; a volatility stop plus a morning-only window turns the family**. | 2026-11-10, in-sample: median stop 0.6 of a 5-min bar range; entries before 11:00 +23.4 R (18) vs −7.3 R after (19) for `rev-strong-touch`. | **Collecting**: `rev-trend-vol`, `rev-strong-vol` in `REVERSAL_VARIANTS`, live bots since 2026-11-25. | Sessions after 2026-10-30: > 0 net of cost at ≥ 30 dates each. Kill a twin that is ≤ 0 there; its original (`rev-trend-confirm` / `rev-strong-touch`) is the control. Distinct from the fixed 0.5% / 1.0% stops in Ruled out. |
| H19 | **Gap-fill reclaim (`gfr-2r`)**: after a ≥ +2% gap, a fill that holds the prior close and reclaims VWAP is support (Murphy ch. 4, role reversal). | 2026-11-29 screen, 18 tech tickers: latest 40 sessions +0.45 R (26 trades / 12 days, both halves > 0, null p < 0.005) but < 0 on ARM, LRCX, NBIS; holdout (20 before) −0.12 R (9 / 7). 11-27 alone is +10.7 R of +10.5 R over 60 sessions. **Failed its rule.** | **Backtest-only** (not in `LIVE_VARIANTS`). | Harness on sessions after 2026-11-27 only: keep if > 0 at ≥ 30 distinct dates and still > 0 without the best date; kill if ≤ 0 there. A sector-breadth filter (≥ 4 names firing the same morning) is a new variant, pre-registered before it is run. |
| H20 | **Fading a 52-week (or all-time) high/low that sits at a round number works intraday**: entry 0.2% before the zone with no confirmation, stop 2% beyond it, breakeven at +1R, then trail beyond each broken support/resistance + 0.3% (`52w-s2-broken`). | 2026-12-20: last month ANT/SNDK/NVDA 10 trades / 9 days, +0.44 R net, 70% win; 10 large caps × 60 sessions 17 / 16 days, +0.22 R; both beat a same-day random-entry null (p ≤ 0.015). Small n; the shorts had a falling market behind them; 10 of the 17 large-cap trades are AAPL. | **Collecting live**: setup `level_fade`, bot `lvl-52w-s2` (paper, `LIVE_VARIANTS`) since 2026-12-21; screen in `algolab/screens/level_fade_2026_12_20/`. |  Sessions after 2026-12-18 only, rules unchanged: keep if > 0 at ≥ 30 distinct days, > 0 without the best day, null p < 0.05; check long and short apart. Kill if ≤ 0. |
| H21 | **Sizing a day trade by an entry score with the sector's push in it beats a flat $1,000** (`bot-gap-score`, `xfade-score`: weak = skip, medium $1,000, strong $2,000). | 2026-12-23 first look, 60 sessions, six tickers: no support. `xfade`: strong −0.16 R (32) vs weak −0.17 (42), p 0.38; gap: strong −0.30 (9) vs weak +0.11 (5), p 0.90, 10 days. | Open: collecting on paper from 2026-12-23. | Live entries after 2026-12-23, against the original on the same entries, in R and in $ per $1,000 invested. After 43 sessions: keep only if strong beats weak by a day-clustered interval clear of 0; drop if strong ≤ weak on ≥ 30 distinct days. |
| H23 | **Buying the double bottom when its second low is confirmed beats waiting for the neckline.** | 2026-12-27, 12 tickers × 60 sessions, fee gate on: same 1R target `xfade-early-1r` +0.18 R (50 trades / 25 days, null p 0.015, clustered t 1.1) vs `xfade-dbl-bottom` +0.05 R (94 / 39). With the neckline as target (`xfade-early`, `-tight`) no support: null p 0.34 / 0.19, < 0 without the best day. | **Collecting**: live paper bot `xfade-early-1r` (has not passed the rule). The neckline-target versions were not added. | Sessions after 2026-12-24 only, rules unchanged: keep `xfade-early-1r` if > 0 at ≥ 100 distinct dates and still > 0 without the best date; kill if ≤ 0. |

(H7 is reserved for the `rev-gapfill` proposal in `docs/plans/2026-10-21-sndk-snapshot-review.md`.)

---

## Session log

### 2026-06-18 — first post-mortem + measurement overhaul

**What the book said (verified):** 28 closed, 17W/11L, 60.7%, avg +1.87%, +$449.62.
target_hit 13/13, stop_hit 0/9, expired 4/6. Best: Support-test 6/6. Worst:
Momentum/gap 0/3, the NOK-87 pullbacks. bot-GO (strict GO) was the *worst* bot at
40%. See **Ruled out** for why most sub-group splits don't survive scrutiny.

**Assumptions challenged this session:**
- *Assumed* a higher score should win more → **challenged**: at n=28 the score is
  ~uncorrelated with outcome; the "80+ loses" story was one duplicated idea.
- *Assumed* the breakout/throwback model improves results → **challenged**: same
  win-rate as immediate, less profit. Kept (H4) but flagged.
- *Assumed* per-check pass-rates reveal what to fix → **challenged**: too few
  checked trades, too many checks; fishing risk.

**Changes shipped (code):**
1. **Schema v4** (`stockanalyzer/data/store.py`):
   - `trade_indicators` now persists **adx, plus_di, minus_di, bb_upper,
     bb_lower** — the famous guards the score already used but never stored, so
     post-mortems were blind to them.
   - `trades.cohort_id` — deterministic id grouping the same idea across bots
     (`_cohort_id`). Backfilled for existing rows.
   - **Repaired** 6 NOK rows whose `closed_ts` was NULL / near-epoch (broke any
     holding-period analysis). Recovered from the human `closed` text.
2. **`algorithm_correctness()`** (store + `virtualbook` wrapper): idea-level,
   deduped report. Surfaced in the app's Algorithm-evidence panel and in
   `algolab/analyze.py`.
3. **Daily-MACD GO veto** (`stockanalyzer/explain/swing.py`, `_macd_against`): a
   long can't reach GO while the daily MACD histogram is **negative and still
   falling** (mirror for shorts). Implements H1. Reads a true daily frame only;
   no-ops when absent (controlled fixtures unaffected).
   - **Assumption challenged in review:** the naive "MACD < signal" veto was
     caught over-suppressing the textbook buy-the-dip (a healthy pullback rolls
     MACD under signal). Lesson logged so we don't reintroduce the raw-cross
     version: a momentum-crossover veto must require *deterioration*, not just
     the cross. Tests `test_macd_veto_lets_a_stabilizing_buy_the_dip_through`
     guard against regressing this.

**Bug caught + fixed in review:** `_repair_closed_ts` originally caught only
`(ValueError, TypeError)`, but `time.mktime` raises `OverflowError` on
out-of-range years — and since the repair runs inside the migration on *every*
connect, one bad `closed` string (e.g. from a hand-edited JSON import) would have
bricked the DB permanently. Now catches everything and falls back to `opened_ts`.
Test: `test_repair_closed_ts_survives_out_of_range_year`.

**Deliberately NOT done (and why):** did not re-weight any swing-check, did not
delete any setup, did not change the score formula — n is far too small; per the
guardrails that would be overfitting. Those wait for H2/H3 to accumulate data.

**Next session, start here:** run `analyze.py`; if idea count has grown
meaningfully (say ≥60), begin testing H2 (score/R:R calibration). Otherwise just
keep logging and confirm the MACD veto (H1) isn't over-suppressing GOs.

### 2026-06-21 — Gap-and-Go day-trade engine + adaptive radar + managed exits (H5)

**What changed (code), all additive — baseline preserved:**
1. **Adaptive radar CPU** (`app.py` `_radar_tier`/`_radar_panel`): the radar
   fragment ticks every 5s but each ticker recomputes only when its tier is due
   (HOT 5s · WATCH_CLOSE 10s · BUILDUP 25s · FAR 60s), so far-away buildups stop
   burning CPU. Far buildups now cost ~1/12 of a hot name. No trade-logic change.
2. **Gap-and-Go (Carter ORB) intraday rules:**
   - New `stockanalyzer/session.py` ET clock: opening-range freeze (first 15 min,
     **no entries**), the 9:45–11:30 entry window, the Friday flatten cutoff.
   - Radar escalates to WATCH_CLOSE/HOT toward the opening-range HIGH **only** for
     a real **gap-up** (open > prev close +2%) **inside the morning window**;
     non-gappers/afternoon fall back to swing tiering.
   - **Volume confirmation**: `swing.py` `go` now requires RVOL > **1.5** for
     *breakout* setups (scoped so it doesn't suppress quiet pullback/support buys
     — preserves the H1 buy-the-dip lesson). Gap-and-Go entry needs RVOL > 1.5 too.
3. **Managed exits, MEASURED (H5):** two new bots take the *same* ORB entry
   (hard stop just below the opening-range LOW, 2R target, shared `cohort_id`):
   - `bot-gap-fixed` — fixed stop/target control.
   - `bot-gap-mgd` — (a) cautious protective stop: spread-adjusted breakeven at
     +1R then trail the tighter of 3×ATR chandelier and 5-min EMA8, **ratchet-only**;
     (b) smart trend-flip: a flip (conf ≥0.6) or a 5-min close below EMA8 *tightens*
     the stop to test the move (never market-dumps a winner on one noisy bar);
     plus a Friday weekend-flat. Applied in `store.manage_trades` (managed rows
     only) — `mark_trades` and the existing bots are untouched.
4. **Risk realism:** `_SPREAD_PER_SHARE = 0.02` (flat $/share) — breakeven =
   entry + $0.02; managed closes and `_cost_basis_block` deduct the flat per-share
   spread (baseline `_close_row` default `spread=0.0`, byte-identical).
5. **Schema v5**: `init_stop, mfe_pct, mae_pct, stop_moves, managed, entry_rvol,
   hold_weekend` + `trade_events`. `algorithm_correctness` now filters `managed=0`
   so the idea-level baseline is unchanged. `store.managed_vs_fixed()` + an
   `analyze.py` section + an app panel surface the paired comparison.

**Assumption challenged:** the naive "plan.go needs RVOL>1.5" would have suppressed
textbook low-volume pullback buys (pullbacks trade quiet) — re-derives the H1
mistake in volume form. The volume gate is now **scoped by setup type**, not blanket:
breakout / gap-and-go / momentum-gap need a **surge** (rvol > 1.5); pullbacks need
**drying** volume (rvol < 1.0 = seller exhaustion, a *low*-volume pass, never blocked
for being quiet); all other setups get no volume veto. Guards:
`test_pullback_on_heavy_volume_is_not_go` + `test_clean_pullback_stays_go_with_strong_score`.

**Measurement honesty:** the shared ORB entry rules reset the historical baseline,
so pre/post comparisons across this change are invalid. The **only** clean read is
the paired `managed_vs_fixed` (same entry, two exits). At today's n that is **zero
pairs** — H5 is *collecting*, not concluded. No score re-weighting was done.

**Next session, start here:** run `analyze.py` view 4 (MANAGED vs FIXED). If pairs
≥~30 with a positive mean Δ, the management earns its place; if negative, inspect
which rule (over-tight trail? premature trend-test?) is bleeding the edge before
touching thresholds in `manage.py`.

---

### 2026-07-21 — live-mode responsiveness (no algorithm change)

**Nothing in this entry touches scoring, entries, exits, or the book.** It is
recorded here only because the first plan for it *would* have — see the new
"speed up the radar by fetching fewer timeframes" item under **Ruled out**.

**Problem:** live mode felt stuck and the chart froze. Cause was structural, not
algorithmic: a single `@st.fragment(run_every="1s")` rebuilt the *entire*
dashboard every second, including two full Plotly figures, while the 5s radar and
30s portfolio fragments competed for the same per-session script lock.

**Changed:**
1. Live mode split into three sibling fragments by how fast the content actually
   changes — FAST 1s (price header, HTML only), MID 3s (heartbeat, bots, flip
   detection, event feed), SLOW 15s (plan, orders guide, candlestick chart,
   chips). Shared engine/plan state moved to `ss.live_shared`, rebuilt only in the
   slow frame, so the fast frames never touch the network.
2. Chart viewport (`_stable_focus`) computed **once per (ticker, timeframe,
   interval)** instead of on every redraw. It was derived from the last 40% of
   bars, so it crept with each new bar and the plot drifted under the user.
3. Candle-size picker (5m / 15m / 30m) via local roll-up — `data/resample.py`,
   pure + unit-tested. Coarser candles are exact integer multiples of the fetched
   5m bars, so switching costs **no** network call and no rate-limit budget. The
   engine is re-run on the rolled-up frame (indicator columns are deliberately
   dropped — RSI on 5m ≠ RSI on 15m) and memoized per last-bar.
4. Radar: reuse the `AnalysisResult` already in hand instead of re-entering
   `st.cache_data` via `_quiet_price` purely to read one float (that path pays a
   full unpickle of a seven-timeframe result). Behaviour identical.
5. Added an opt-in frame-timing panel (sidebar → "⏱ Show frame timings").

**How we know it worked — measured, after hours, 2026-07-21:**

| fragment | p50 | p95 | budget |
|---|--:|--:|--:|
| fast · price header | 1 ms | 2 ms | 1000 ms |
| mid · pulse/bots/feed | 1 ms | 1 ms | 3000 ms |
| slow · chart/plan | 407 ms | 448 ms | 15000 ms |
| radar | 9 ms | **4386 ms** | 5000 ms |

The 407 ms chart rebuild used to run **every second** against a 1000 ms budget —
~40% duty cycle before the radar took its share, which is exactly the backlog that
made the UI feel frozen. It is now ~2.7%.

**Next session, start here:** radar p95 is **4386 ms against a 5000 ms budget** —
it only passes because most tickers are idle-tiered after hours, and it will blow
the budget during RTH. That is the next thing to fix, and the fix is *not* fewer
timeframes (see Ruled out): move `_run_quiet` + `virtualbook` marking onto a
background worker thread (the `RealtimeStream` pattern in `data/realtime.py`) and
let the fragment read a snapshot. Re-measure with the timing panel during market
hours before and after.

---

### 2026-07-22 — reversal-at-support day-trade family (H6, collecting)

**Why:** the swing setups aren't built for day trading — they target multi-day
walls on a volatility budget, so a quick intraday dip-buy at support never
surfaces. Added a *family* of fast reversal-at-support setups, built the same way
as the Gap-and-Go engine (H5): one pure as-of function the live radar and
`daytrade_backtest.py` share verbatim (no drift), driven by a config list.

**What changed (code), all additive — nothing re-weighted, no schema change:**
1. New `stockanalyzer/analysis/reversal.py` — `reversal_signal(card, intraday_df,
   price, higher_trend, prev_close, asof_ts, cfg)`. Guard order: at support in the
   lower 35% of the day's range → trend/strength gate → reversal print (confirmed
   mode) → non-degenerate geometry → the **~3% go/no-go aim** (capped just under
   the nearest resistance; skip if < 2.5%). Stop is hard, just below support. It
   consumes `build_day_card` (session low, mapped supports, **volume battle-zones**
   as support confidence) — no new data path.
2. `REVERSAL_VARIANTS` — the starter matrix over two risk axes: entry
   `touch` (aggressive, first tag) vs `confirmed` (bullish reclaim); trend
   `with_trend` (dip-buy only when the daily trend is up, stands aside on a
   gap-down ≤ −2%) vs `strong_support` (any trend, but the level needs ≥2
   confirmations). Four bots: `rev-trend-touch/-confirm`, `rev-strong-touch/-confirm`.
3. `app.py` `_run_reversal_bots` opens one bot per fired variant (`horizon_days=1`,
   own `cohort_id`) and surfaces a `🔄 Reversal @ support` line on the radar card.
   Shares the ORB opening-range freeze.
4. `daytrade_backtest.py --variants` now prints a reversal `fires/wins/WR/expR`
   sweep next to the ORB one, replaying the **same** `reversal_signal` bar-by-bar
   (as-of, no lookahead); per-day contexts are built once and reused across
   variants.

**Pre-registered hypotheses (test as data accumulates — do NOT cull on one
session):** (a) does `confirmed` entry beat `touch` on expectancy, or does the
worse fill eat the higher hit-rate? (b) does `strong_support` (battle-zone-backed)
justify taking counter-trend reversals, or is `with_trend` strictly better? Judge
at the **idea level** (`algorithm_correctness` by `cohort_id`), ~100+ independent
closed ideas before any per-variant claim — same guardrail as H5. Each variant is
a genuinely distinct idea (different entry/stop), so they get distinct cohorts, not
one plan copied across bots.

**How we'll know:** run `daytrade_backtest.py <tickers> --variants` for the
counterfactual fire/WR/expR ranking now; let the live bots accrue paired closed
ideas for the real read. No baseline was reset (all additive), so existing swing
and Gap-and-Go measurements are unaffected.

---

### 2026-07-26 — interactive replay simulator (observation surface, no algorithm change)

**Why:** we could analyse *now* and backtest *offline*, but there was no way to sit
inside a past session and watch it develop. `daytrade_backtest.py` already replayed
a day bar-by-bar with strict no-lookahead — it just printed a table at the end. You
couldn't see the chart move, pause on a bar, or take the trade yourself. That makes
two things hard: judging a setup without hindsight bias, and *learning* the tape.

**This entry changes NO algorithm behaviour.** `orb.py`, `reversal.py`, `swing.py`,
`engine.py`, `daycard.py` and `store.py` are untouched, `SCHEMA_VERSION` stays at 5,
and no live gate, weight or threshold moved. It is a new way to *observe* the engine.

**What changed (code):**
1. **`stockanalyzer/analysis/asof.py`** — the as-of reconstruction (`asof_intraday`,
   `asof_daily`, `asof_reports`, `decision_rep`, `higher_trend`, …) **moved** out of
   `daytrade_backtest.py`. The CLI now imports it under its old private names, so its
   body is unchanged (verified: the `--variants` run reproduces the prior output).
   This extends the H5/H6 "one pure as-of function, no drift" rule to a third
   consumer. `tests/test_asof.py` pins it with an **import-identity test** — a future
   edit cannot silently re-copy the logic and let the two versions drift.
2. **`stockanalyzer/replay.py`** — headless engine. `precompute_day` walks 09:45 →
   15:55 and freezes each bar's complete decision (swing plan scalars + all four
   reversal variants + the ORB verdict + the blocking gate) into an immutable
   `ReplayBar`. `apply_bar` runs the book forward one bar: `manage` → `mark`
   (low → high → close, so an ambiguous bar resolves stop-first using the store's
   own fill logic) → auto-place *after* marking, so a position is never judged
   against the bar that opened it.
3. **`replay_page.py` + `ui_common.py`** — the Streamlit page and the shared
   presentation helpers extracted so `app.py` can import the page without a cycle.
   `explain/snapshot.py` likewise now holds the three snapshot builders, so the
   radar, the bots and the replay all store identically-shaped context (a divergent
   builder would silently degrade `trade_stats`' `by_setup` grouping to "?").

**Measured (AMD, 2026-07-22, this machine):** `analyze_timeframe` 29–39 ms ·
`asof_reports` (5 calls) **121 ms/bar** · full-day precompute (75 bars) **9.6 s** ·
`candlestick_figure` at 384 bars **200 ms build + 60 ms serialize**. The *chart* is
4× the per-bar *decision*, which is why the day is precomputed once and why faster
playback advances more bars per tick rather than ticking faster (the same lesson
live mode learned at `_LIVE_FAST_S`).

**Isolation.** Practice trades go to `.replay/<TICKER>-<YYYYMMDD>-<n>.db`, never
`trades.db`, so `trade_stats` / `algorithm_correctness` over the real book are
unaffected. The **subdirectory is load-bearing**: `store._ensure_schema` seeds a
brand-new DB from `<db_path>.parent/.virtualbook.json`, so a replay book at the repo
root would silently inherit ~100 real trades. Pinned by
`test_replay_db_does_not_absorb_legacy_json`, which also asserts the failure mode
still exists (a book placed beside the JSON *does* inherit it) so the test can't go
vacuous. Bots keep their **live trader names** — isolation is by file, and identical
names make a replay scorecard comparable row-for-row with the live one.

**The no-lookahead invariant** is the flagship test
(`test_bar_state_is_identical_whether_stepped_or_truncated`): the state at bar *i*
must be identical whether the engine walked there or whether every later bar was
physically deleted from the input. If anything in the stack peeked forward, deleting
those bars would change the answer.

**New open observation (do NOT "fix" without a deliberate decision):**
`orb.opening_range` measures the gap from `_session_bars(df)["open"].iloc[0]`, which
with `prepost=True` intraday data is the **pre-market open, not the 09:30 open**.
On AMD 2026-07-22 that is 533.24 vs a regular open of 526.875 — a ~1.2 pp difference
in the measured gap, i.e. it can flip the 2% `GAP_MIN_PCT` gate near the boundary.
The live radar and the backtest share this behaviour, so the replay reproduces it
faithfully rather than diverging. Whether the gap *should* be measured from the
regular open is a real question — but it is an algorithm change, needs its own
entry, and must be judged on ideas, not on one session.

*Status (2026-11-04): this observation is addressed by the 2026-10-21 entry below, and
the 2026-11-04 entry adds a live-session example where the pre-market open flipped the gate.*

**How we'll know it worked:** the replay is a measurement instrument, so the test is
usage — load a day, run the bots, and check that the fired/blocked verdicts match
what `daytrade_backtest.py <ticker> --verbose` prints for the same day. Any
disagreement means the shared as-of path has drifted, which is exactly what the
import-identity test exists to prevent.

---

### 2026-10-21 — replay multi-day scan + replay daily-window fidelity (no algorithm change)

**Why:** the replay simulator answers "what happened on this day", but most days
nothing happens — stepping through them one ten-second rebuild at a time wastes the
session. `stockanalyzer/replay_scan.py` runs the same headless replay over a ticker
list × a set of days (every bot on, a throwaway book per day) and summarizes each
ticker-day — signals, the bots' trades and R, the idea count, the modal blocking gate
— so the 🔎 Multi-day scan view on the Replay page can point at the days worth
replaying. Rows are cached in `.replay/scan-cache.db`, keyed by a hash of the
decision code (`analysis/`, `explain/`, `verdict/`, `replay.py`, `strategy.py`,
`virtualbook.py`, `data/store.py`), so any algorithm change re-scans instead of
serving the old algorithm's answer.

**No gate, weight, threshold or `SCHEMA_VERSION` moved.** Two *harness* changes do
shift replay numbers, and are recorded here so they aren't mistaken for an
algorithm effect:
1. The replay/backtest intraday window is now yfinance's 60-day maximum
   (`replay.INTRADAY_PERIOD`), up from 1 month — more days, same per-day logic.
2. `replay.daily_for_day` rebuilds the 1-month daily frame as the trailing month
   **before the replayed day** (from the 6-month frame). Previously it was the
   month fetched *today*, so a session three weeks back saw only ~1 week of prior
   daily bars — often below `MIN_BARS`, silently dropping the M1 report the live
   radar had on that morning. `daytrade_backtest.py` uses the same window, so the
   replay ↔ backtest agreement check below still holds. `prev_close` now comes from
   the 6-month frame (identical values for recent days; defined for older ones).

**Statistical discipline still applies.** A scan's 🟢 days are a *finding aid*, not
evidence: they are one ticker list over ≤60 days, and the per-day "ideas" column is
the number to read, not the trade count (several bots copy one plan). Don't tune a
gate from a scan grid — use it to pick days, then judge with `algorithm_correctness`.

**How we'll know it worked:** a 🟢 cell's trades must match what the single-day
replay shows for that day with all three bot toggles on and the day revealed —
`tests/test_replay_scan.py` pins that the summary is built from the same
`apply_bar → force_flat → scorecard` path.

---

### 2026-10-25 — `setups/` package, setup-lab skill, 12-idea screen on SNXX/SNDQ/NBIZ/NBIC (algorithm change: two setups added)

**Algorithm change: two setups added** (`silver_bullet`, `double_bottom`). Since
2026-10-31 adding or removing a setup counts as an algorithm change even before a
bot trades it, because the net result depends on which setups exist (`CLAUDE.md`,
the `algo-gate` setup inventory). **No bot trades them yet**, and every existing
bot decides as before: the gate's behavioral probe shows 0 changes. `orb.py` and
`reversal.py` moved verbatim from `analysis/` to `stockanalyzer/setups/` (only
their relative imports changed); callers import from the new path.

**What changed (code):**
1. `stockanalyzer/setups/`: one file per setup. `orb.py`, `reversal.py` (moved);
   `silver_bullet.py`, `double_bottom.py` (new); `base.py`, the contract new setups
   follow (`signal(SetupContext, cfg) -> SetupDecision`; `fire()` refuses stop ≥
   entry and targets < 1R); `harness.py`, the bar-by-bar backtest
   (`python -m stockanalyzer.setups.harness TICKERS --days 40 [--offset N] [--null 200]`).
   Judging reuses `replay.judge_intraday` (stop-first, flat at the 15:55 close),
   minus $0.02/share round trip.
2. `replay_scan._ENGINE_SOURCES` now includes `setups`. Without it, an edit to
   `orb.py`/`reversal.py` after the move would have served stale scan rows.
3. `.claude/skills/setup-lab/`: the idea → spec card → module → tests →
   backtest → record loop, with a jargon → code glossary (FVG, CE, sweep, MSS…).

**The screen (rules and pass rule written before the first run).** 12 pasted
ideas (ICT Silver Bullet, prev-PM Judas swing, London raid, ORG PM reversion,
lunch raid, prev-AM draw, range break, second chance, extension double bottom,
failed breakout, ABC + EMA9, resistance → support) coded to common rules: 5-min
bars, long only (the inverse ETF is the short side), entry at the trigger bar's
close or a resting order's level, 0.1% stop buffer, skip < 1R, stop-first, flat
at 15:55, one trade per idea per ticker-day, $0.02/share. Tickers: SNXX (2x long
SNDK), SNDQ (2x short SNDK), NBIZ (2x short NBIS), NBIS standing in for **NBIC**
(Corgi 2x long NBIS: median 9 of 78 five-minute bars trade, ~8k shares/day,
untradeable intraday). Pick on the latest 40 sessions (2026-08-28..10-23),
confirm on the 20 before (07-31..08-27). Pass rule: ≥ 8 trades; avg net R > 0 in
both halves, with the best day removed, and on both underlyings.
The ideas the source states as shorts were coded as their long mirror. Not
modelled: SMT vs NQ/ES/YM, news pauses, the London session (stocks don't trade
it; the pre-market range stood in), 1-min triggers.

| Idea | 40d n | avg net R | holdout n | avg net R |
|---|--:|--:|--:|--:|
| I1 Silver Bullet (long mirror) | 9 | +0.50 | 3 | +1.44 |
| I2 Judas swing, prev PM range | 10 | +0.54 *(2nd half −0.25)* | 1 | −1.15 |
| I3 pre-market raid (London adapted) | 6 | −0.38 | 2 | −1.03 |
| I4 opening-range gap, PM reversion | 14 | −0.15 | 7 | −0.78 |
| I5 NY lunch raid | 45 | −0.13 | 22 | +0.31 |
| I6 prev AM draw (mirror) | 15 | −0.37 | 3 | −0.61 |
| I7 consolidation range break | 118 | +0.02 | 63 | −0.05 |
| I8 second chance (break & retest) | 57 | −0.23 | 35 | −0.42 |
| I9 extension fade, double bottom | 57 | +0.18 | 25 | +0.11 |
| I10 failed breakdown | 99 | −0.52 | 56 | −0.19 |
| I11 ABC + EMA9 trail | 7 | +0.00 | 9 | −0.38 |
| I12 resistance → support | 22 | −0.35 | 16 | −0.22 |

Passed: **I1** and **I9**, now `silver_bullet.py` and `double_bottom.py`. The
production harness reproduces the screen trade for trade (same 57 + 9 entries).
Harness numbers, NBIS costed at its own price:

| Setup | 40d (dates) | win % | avg net R | halves | best day removed | holdout 20d | 60d | null p |
|---|--:|--:|--:|---|--:|--:|--:|--:|
| `xfade-dbl-bottom` | 57 (34) | 63 | +0.21 | +0.22 / +0.20 | +0.18 | +0.13 (25) | +0.19 (82 / 48) | 0.005 |
| `sb-am-bias` | 9 (9) | 44 | +0.55 | +1.26 / +0.34 | +0.17 | +1.49 (3) | +0.78 (12) | 0.045 |

Null = every trade re-entered at a random bar of the same ticker-day with the
same risk % and R target (200 reps); its mean was −0.10R and −0.16R.

**Read this honestly:**
- The two windows had **opposite regimes**: Aug SNDK +16% / NBIS +16%;
  Sep–Oct SNDK −17% / NBIS −27% (SNXX −37%, NBIZ +48%). The double bottom was
  positive in both, each time mostly on the leg trending up (Aug: SNXX +0.20,
  NBIS +0.17; Sep–Oct: NBIZ +0.50, SNDQ +0.51; the down-trending legs ≈ 0). So it
  behaves like a with-trend dip buy. That split was found after the fact, so it is
  H8's next pre-registered variant, not a rule.
- The edge is small: +0.2R on a 1R target at ~61% wins; cluster t ≈ 1.7. One
  bad week erases a month.
- Silver Bullet, the best known of the 12, has the best average per trade, but
  12 trades in 60 sessions is an anecdote (H9).
- Judas swing (I2) looked good on its average and failed the rule: the second
  half and the best-day-removed checks were negative. The rule did its job.
- The source ideas assume 1-min triggers for several setups; all of this is
  5-min.

**Not done (on purpose):** no live wiring, no replay bot, no threshold sweep. A
bot for either setup is its own `[ALGO]` PR with the user's approval.

**Next session, start here:** after ~20 new sessions (late Nov 2026) run
`python -m stockanalyzer.setups.harness SNXX SNDQ NBIZ NBIS --days 20` on only the
sessions after 2026-10-23. That is the first true out-of-sample read for H8/H9.

---

### 2026-10-31 — persistence: SQLite `store.py` retired (no decision change; algo-gate BLOCKED statically, 0 behavioral flips)

**What changed:** `stockanalyzer/data/store.py` (SQLite `trades.db`) is gone.
`virtualbook`, `papertrade`, `manage`, the replay simulator and
`algolab/analyze.py` now go only through the SQLAlchemy repositories
(`db/repositories/trades.py`, `paper_trades.py`) — the same PostgreSQL path the
live bots already used. Older entries above that cite `store.<fn>` map 1:1 onto
`TradeRepository.<fn>` (`trade_stats` → `stats`, `manage_trades` → `manage`,
`mark_trades` → `mark`, `query_closed_trades` → `closed_trades`); the
fill/stop/expiry/cohort logic is the same code the live book runs.

**Replay books** are now *sandbox* books (`db/sandbox.py`): one SQLite file per
practice attempt under `.replay/`, with the full app schema, bound to the
repositories only inside `with replay.book(path)`. A replay can no longer create
the application engine at all (pinned by `test_replay_book.py`).

**Gate:** `scripts/algo_gate.py --base origin/feat/main-safe-merge` → **BLOCKED**
on the static layer only (execution functions `mark`/`manage`/`open_position`/
`apply_bar` were edited). Behavioral layer: swing plans 200/200, `_BOTS` table
24/24, replay intraday bars 68/68, walk-forward backtest 200/200 — **0 changed,
0 decision flips**, backtest headline identical (32 traded, 75.0% WR).

**Known differences** (all were already true of the live PostgreSQL book, so the
replay now matches live instead of the retired SQLite path):
1. a managed `weekend_flat` close stores the spread-adjusted exit price (P&L was
   already spread-adjusted) — in the replay this nudges `trade_r` for that one
   exit reason on Friday sessions;
2. a sandbox/user book ignores any `.virtualbook.json` (no more JSON seeding).

**What it means for the loop:** the book is **per user**, so run
`python algolab/analyze.py --user <name>` (with `DATABASE_URL` set; on the NUC via
`docker compose exec app …`). A legacy `trades.db` can still be imported with
`scripts/migrate_legacy_data.py`, which now also carries over each trade's
signals / indicators / verdict / swing-checks, so view 3 (losing-trade patterns)
covers imported history too. No baseline reset — no score, setup or exit rule
was touched.

---

### 2026-11-02 — reversal iteration: once-per-day entries, 2 variants kept, knife guard for strong support (ALGORITHM CHANGE)

**What changed (code):**
1. **One entry per ticker per day, every bot** (owner's rule). `virtualbook.has_open`,
   which every bot entry path checks (live radar, radar worker, replay), is also true
   when the bot already had a position on the ticker filled today (ET);
   `TradeRepository.entered_since` on `activated_ts`. The human trader `me` is not
   limited; an order that never filled doesn't count. The replay passes its bar clock.
2. **Reversal family pruned to the two survivors**: `rev-trend-confirm`,
   `rev-strong-touch`. `rev-trend-touch` and `rev-strong-confirm` retired (Ruled out).
3. **Knife guard for strong support**: `strong_support` stands aside on a gap-down
   ≤ −2% too (`with_trend` already did).

**How it was chosen (pre-registered in `algolab/screens/reversal_2026_11_02/screen.py`):**
per-bar reversal inputs for 12 tickers x 59 sessions were cached once
(`contexts.py`, `.local/rev-ctx`, 22 min), then 4 variants x 5 filters (none / knife /
green day / after 10:30 / all three), all with the once-per-day rule, were judged like
the replay book (open at the bar close, stop-first, flat at the close, $0.02/share).
Picked on the latest 40 sessions (Sep 4 – Oct 30), checked on the 19 before (Aug 10 –
Sep 3).
- Nothing passed the strict pick rule (≥ 15 trades, > 0 in both halves and without the
  best date). The two changes that improved **both** windows were kept:
  once-per-day (rev-strong-touch −148 → −16 R on the screen window, better or flat on
  the holdout) and the strong-support knife guard (rev-strong-touch −15.6 → +2.0 R
  screen, +2.5 → +5.9 R holdout).
- Iteration 2 (wider stop) was rejected; see Ruled out.
- Regime matters: in the rising Aug window dip-buying worked (rev-trend-confirm 60% win,
  5 trades); in Sep–Oct it failed, worst on the leveraged ETFs.

**Real-history replay A/B** (`scripts/algo_replay_ab.py --mode full --all-days`, base =
`feat/main-safe-merge`, 12 tickers, 2026-08-10 → 2026-10-30, every day, 708 ticker-days):
**TRADES DIFFER, no regression.**

| Bot / setup | Family | Trades | Days | Win % | Avg R | Net R | Δ net R |
|---|---|---|---|---|---|---|---|
| `bot-gap-fixed` | orb | 29 → 29 | 19 → 19 | 52% → 52% | +0.05 → +0.05 | +1.34 → +1.34 | +0.00 |
| `bot-gap-mgd` | orb | 29 → 29 | 19 → 19 | 55% → 55% | +0.05 → +0.05 | +1.49 → +1.49 | +0.00 |
| `rev-strong-confirm` **(removed)** | rev | 36 → 0 | 15 → 0 | 8% → – | -0.45 → – | -16.02 → +0.00 | +16.02 |
| `rev-strong-touch` | rev | 163 → 37 | 38 → 27 | 10% → 19% | -0.33 → +0.43 | -53.06 → +16.07 | +69.13 |
| `rev-trend-confirm` | rev | 24 → 12 | 11 → 11 | 21% → 25% | +0.22 → +0.97 | +5.32 → +11.63 | +6.31 |
| `rev-trend-touch` **(removed)** | rev | 88 → 0 | 16 → 0 | 7% → – | -0.50 → – | -43.65 → +0.00 | +43.65 |
| `sb-am-bias` | setups | 47 → 47 | 36 → 36 | 43% → 43% | +0.49 → +0.49 | +22.97 → +22.97 | +0.00 |
| `xfade-dbl-bottom` | setups | 242 → 242 | 59 → 59 | 54% → 54% | +0.05 → +0.05 | +13.07 → +13.07 | +0.00 |
| **Whole book** | | 658 → 396 | | 33% → 49% | | **-68.54 → +66.57** | **+135.11** |

Swing bots are not in this A/B; the once-per-day rule can only stop a swing bot from
re-buying a ticker the same day it closed one.

**Open hypothesis (H11):** reversal-at-support works on regular stocks but not on daily
2x ETFs (both windows: ETFs negative, stocks positive, but stocks n ≤ 11 per window).
Test on new sessions before any ticker filter.

**How we'll know:** run `algo_gate.py --history full` on sessions after 2026-10-30
(refetch with `--refresh`); keep the two variants if their net R stays > 0 over ≥ 30
distinct dates each; drop a variant if it is ≤ 0 there.

---

### 2026-07-27 — quote day-change fix when the daily feed skips a session (no algorithm change)

**Why:** INTC's price header printed a "day change" roughly double the real
one-day move. Root cause: `pipeline._fallback_quote` takes `prev_close` from
`daily.df["close"].iloc[-2]` and *assumes* that row is the immediately preceding
session. yfinance's daily bars occasionally drop a session entirely (here Friday
2026-07-24 was missing while Monday was present), so `iloc[-2]` silently spanned
two trading days.

**This entry changes NO algorithm behaviour.** No gate, weight, threshold or
`SCHEMA_VERSION` moved; only the displayed quote (`prev_close` / `regular_close`)
is corrected.

**What changed (code):**
1. `data/market_session.session_closes(df, n)` — the last `n` distinct trading days'
   REGULAR-session closes from an intraday frame, most recent first.
2. `_fallback_quote` cross-checks the daily frame against the 5D/1D intraday frame,
   which gets every session's bars as they trade: if intraday knows a newer session
   than the daily frame, both closes come from intraday; if the latest day matches
   but the session *before* it differs, `prev_close` comes from intraday.

**How we'll know it worked:** `tests/test_fallback_quote.py` reproduces the INTC
gap (Thu → Mon daily, Friday present intraday → `prev_close` is Friday's close,
day change −2.58%, not the 2-day move) and pins that the common no-gap case is
left untouched.

---

### 2026-10-21 — gap measured from the 09:30 open, not the pre-market open (ALGORITHM CHANGE)

**Supersedes the "open observation" in the 2026-07-26 entry.** That entry flagged
that `orb.opening_range` took the gap from the first bar of the day, which with
`prepost=True` data is the **04:00 pre-market open**, and judged it a near-boundary
risk. A replay of SNDK 2026-10-12…20 shows it is systematic: the bot's gap was off
on **all 6 days**, by 0.4–2.3 pp, always toward zero:

| Day | Bot's gap (pre-market) | Real gap (09:30) |
|---|--:|--:|
| 10-13 | −3.4% | −5.5% |
| 10-16 | −1.1% | −3.3% |
| 10-19 | +3.4% | +4.6% |

The reversal family had the same bug by another route: it backed `session_open`
out of `card.day_change_pct`, which `build_day_card` also measures from the first
(pre-market) bar. On 10-16 (real −3.3%) the `with_trend` "gap-down ≤ −2% is a
knife" guard read −1.1% and **would not have stood aside**, on a day that closed
at its low.

**What changed (code):**
1. `data/market_session.regular_open(df)`: open of the first REGULAR bar of the
   latest ET date; `None` until 09:30 exists.
2. `orb.opening_range` uses it (returns `None` if there is no regular bar yet).
3. `DayCard.session_open` (new, default `None`) is set from it in `build_day_card`;
   `reversal_signal` prefers it and only falls back to the old `day_change_pct`
   derivation when the card has no regular-session bars.

**Deliberately NOT changed:** `DayCard.day_change_pct`, session high/low,
range position and battle zones still span pre-market. They are separate
behaviours (display + the reversal "lower 35% of range" gate), and changing them
on the same PR would blur what this one measures.

**Measurement honesty:** this changes which days pass the ORB `gap_up` gate and the
reversal knife guard, so **ORB and reversal stats before and after 2026-10-21 are
not comparable**. The H5 paired read (`managed_vs_fixed`) is unaffected: both bots
share the entry. Swing bots are unaffected.

**How we'll know:** `test_gap_is_measured_from_the_regular_open_not_premarket`,
`test_premarket_gap_up_that_opens_flat_is_not_a_gap_up` and
`test_gap_uses_card_regular_open_over_premarket_derived_open` all fail on the old
code. `daytrade_backtest.py SNDK --date 2026-10-16` now prints `gap -3.3% (open
$1348.82 …)`. Next: count how many ORB fires the corrected gate added/removed once
a few weeks of live data exist. Plan with the related L2 overnight-hold issue:
`docs/plans/2026-10-21-sndk-snapshot-review.md` (on the daychart branch).

---

### 2026-10-22 — [ALGO] measured impact of the 09:30 gap reference + skipped-session prev close

**Why this entry:** the two entries above ship together in one [ALGO] PR into `main`.
This records what they do to real trades, and corrects two claims made earlier.

**Corrections to earlier entries (data, not opinion):**
1. The 2026-07-27 quote fix is labelled "no algorithm change". That is wrong for live
   trading: `Quote.prev_close` feeds `orb.opening_range` (the Gap-and-Go gap) and
   `reversal.reversal_signal` in both `app.py` and `radar_worker.py`. On a day the
   daily feed skips a session, it changes the gap and can change trades. It is an
   **indirect** algorithm change. Replay does not exercise it (replay takes
   `prev_close` from the daily frame), so the A/B below cannot show it.
2. The 2026-10-21 entry says the pre-market gap was off "always toward zero". Over
   6 tickers × 22 sessions it is off in **both** directions: INTC 2026-09-30 read
   +5.06% from the 04:00 open against a real +0.10%; TSLA 2026-10-16 +3.93% vs +1.82%.

**Measured (real-history replay A/B, every bot on):** INTC AMD NVDA TSLA PLTR SMCI,
2026-09-22 → 2026-10-21, 132 ticker-days, identical yfinance bars on both trees.
- Gap-ups ≥ +2%: 8 days by the old measure, 16 by the 09:30 open. Median gap error of
  the old measure: 0.88 points against a 2-point threshold.
- Swing (`bot-GO`, `bot-BRK`) and reversal bots: **identical** trades.
- Gap-and-Go (`bot-gap-fixed` + `bot-gap-mgd`): **0 → 8 trades** — exactly the days that
  newly pass the gate (AMD, INTC, SMCI 2026-10-02; TSLA 2026-10-21). 1 win, 3 losses
  per pair; net R for the whole book −2.35 → −4.81.
- 6 other days newly pass the gap gate but fail later ORB checks: no trade.

**Statistical discipline:** 4 Gap-and-Go ideas is not a sample. This PR fixes a
measurement bug; it does not claim Gap-and-Go is profitable. Judge the bot on
`store.algorithm_correctness` (idea level) after several weeks of live data, and do
not compare ORB/reversal stats across 2026-10-21.

**How we'll know it worked:** the unit tests in the two entries above; the gap shown
on the replay page matches the 09:30 open; and a re-run of the replay A/B on a later
month shows Gap-and-Go firing only on days whose 09:30 gap is ≥ +2%.

---

### 2026-11-04 — pre-market gap read flipped the ORB gate on 3 of 4 tickers in one session (evidence for the 2026-10-21 fix)

**Why this entry:** a read-only replay of 2026-11-04 for SNXX, SNDQ, AMDL and NBIZ
(`replay.precompute_day` + `replay_scan.summarize`, every bot on, throwaway sandbox
books, code without this fix) showed the Gap-and-Go gate reading the wrong gap on
three of the four names. PR #18 is being updated onto `feat/main-safe-merge`, so this
records today's example next to the 2026-10-22 measurement.

| Ticker | Gap read from the 04:00 print | Real gap (09:30 open) | Gate on the old code | With the 09:30 open |
|---|---|---|---|---|
| SNXX | +1.47% | −8.77% | blocked | blocked (no change) |
| SNDQ | −1.13% | +8.44% | **blocked** | fires 10:45, entry 24.77, stop 21.70, target 30.90 |
| AMDL | +11.33% | +0.35% | **fired 09:45**, entry 51.38 | blocked |
| NBIZ | +1.82% | +7.36% | **blocked** | fires 10:40, entry 42.59, stop 37.21, target 53.34 |

- **AMDL, false fire:** the 04:00 print was 51.76 against a 46.49 prev close. ORB
  entered at 51.38, near the top of a 44.95 → 52.24 opening spike, and the stock faded
  all day. `bot-gap-fixed` closed at the EOD price of 47.32 (−7.89%, about −0.63R), and
  `bot-gap-mgd` was stopped at 48.23 at 10:20 (−6.13%, about −0.49R). Together that is −1.12R.
- **SNDQ and NBIZ, missed entries:** with a fixed bracket, each counterfactual entry
  closes at the EOD price for about 0R (SNDQ −0.56%, −0.05R; NBIZ +0.52%, +0.04R). The
  stops sat 12–13% away, below the opening-range lows, so neither the stop nor the 2R
  target came close. `bot-gap-mgd`'s managed exits were not simulated for these two.

**Statistical discipline:** this is one session and three ideas. It shows that the gate
reads the wrong number, and that the error runs in both directions (+11 points
on AMDL, −9.6 points on SNDQ). It does **not** show that the fix has an edge. The
net change on the day is about −1.1R → 0R, which is within noise. Judge Gap-and-Go on
idea-level results after the fix ships, as the 2026-10-22 entry says.

**Re-measured on top of `feat/main-safe-merge`** (`algo_gate.py --history fast`: SNXX,
SNDQ, NBIZ, NBIS, 2026-08-13 → 2026-11-03, bots replayed on 76 of 232 ticker-days,
base = `76e4ec36`). The gate verdict is BLOCKED (intended), with 0 flips on the frozen probes.

| Bot / setup | Trades | Win % | Net R |
|---|---|---|---|
| `bot-gap-fixed` | 9 → 13 | 67% → 54% | +1.71 → +3.14 |
| `bot-gap-mgd` | 9 → 13 | 56% → 46% | +0.45 → +0.25 |
| `rev-strong-touch` | 10 → 5 | 10% → 20% | −0.70 → +4.30 |
| `rev-trend-confirm` | 4 → 2 | 0% → 0% | −4.00 → −2.00 |
| setups (`sb-am-bias`, `xfade-dbl-bottom`) | unchanged | unchanged | unchanged |
| **Whole book** | 125 → 126 | 52% → 53% | **+15.45 → +23.68** |

- **Gap bots:** these are 4 new gap days (NBIS 09-08, NBIZ 08-19, 10-14, 10-16). The
  real-history rule flags both gap bots, because win % fell more than 5 points and
  `bot-gap-mgd`'s net R fell by 0.20. That is 4 ideas. It is the "more Gap-and-Go days, unproven
  bot" effect that the 2026-10-22 entry already describes, not evidence that the fix
  reads the gap wrongly.
- **Reversals:** since 2026-11-02, the knife guard also covers `strong_support`, and it
  now reads the real gap-down. It removed 7 reversal entries on gap-down days, and all
  7 had lost −1R on the base.

**How we'll know it worked:** after merge, the replay of 2026-11-04 shows no AMDL ORB
trade, and shows ORB entries on SNDQ (10:45) and NBIZ (10:40). Going forward, ORB
fires only on days whose 09:30 gap is ≥ +2%.

### 2026-11-26 — setup variants and vol-stop reversals trade live; bot-BRK and bot-gap-fixed retired (ALGORITHM CHANGE)

**What changed (code):**
1. **Six new live bots, to collect data** (owner's decision): `sb-am-bias`, `sb-mkt`,
   `xfade-dbl-bottom`, `xfade-chop` (`stockanalyzer/setup_bots.py`, listed in
   `LIVE_VARIANTS`; a setup added to `SETUPS` later stays backtest-only until listed
   there) and `rev-trend-vol`, `rev-strong-vol` (moved from `REVERSAL_CANDIDATES` into
   `REVERSAL_VARIANTS`). Both the radar worker and the in-app radar run them.
   The setup bots decide on **completed** 5-minute bars only, from the same context
   the harness and the replay build (session so far, previous session, pre-market,
   daily bars before today, QQQ for `sb-mkt`); a resting-order fill whose bar also
   hit the stop is closed at the stop at once (stop-first, as the harness judges it).
2. **Retired:** `bot-BRK` (swing, breakout_wait at score ≥ 55) and `bot-gap-fixed`
   (the fixed-exit Gap-and-Go twin). Gap-and-Go is `bot-gap-mgd` alone. Open
   positions of both close by their own rules.
3. **Idea-level view:** an idea is still judged on its fixed-exit trades; a cohort
   with only managed trades (every Gap-and-Go idea from now on) is judged on those,
   flagged `managed_exit`, instead of dropping out of `algorithm_correctness`.

**Why:** none of the six new bots has passed its keep rule (H8, H9, H15, H16, H18):
they go live to grow n on new sessions, not because they won. The book now pays the
cost of their losses, so judge them on sessions after 2026-10-30 only, by the rows'
own rules, and drop a bot that fails there. H5 (managed vs fixed exit) stops
accruing pairs with `bot-gap-fixed` gone; its answer so far stays in
`managed_vs_fixed`.

**Evidence:** algo-gate on `algo/setups-live-bots` vs `feat/main-safe-merge`, confirmed
mode: **PASS, no regression** (497 vs 476 tests, no new failure; backtest headline
unchanged; 20 swing-probe flips = bot-BRK gone). Fast A/B, 236 ticker-days,
2026-09-03 → 2026-11-25: whole book +1.45 → +6.09 net R (−4.31 → −1.13 after the
common cost); `sb-mkt` +3.72 R (5 trades), `xfade-chop` +3.05 R (21),
`rev-strong-vol` −3.00 R (3, all stops), `rev-trend-vol` no trade; `bot-gap-fixed`
−0.16 R (10) removed. Swing bots are not in the A/B, so bot-BRK's removal is not
measured there.
`xfade-dbl-bottom` 68 → 77 trades only because the harness now reports each setup
trade's exit bar, so the linked-ticker rule refuses 3 overlapping trades instead of
12 (a measurement fix, no decision change).

**How we'll know:** after ≥ 30 new sessions, `analyze.py` per bot and the
idea-level view per setup; apply each hypothesis row's keep/kill rule on sessions
after 2026-10-30 only. Kill `rev-strong-vol` / `rev-trend-vol` if ≤ 0 net of cost at
30 dates; their originals are the control.

### 2026-11-29 — NYSE early-close days end the session at 13:00 (ALGORITHM CHANGE, input fix)

**What changed (code):** `data/market_session.py` gains an early-close calendar
(`is_early_close`: the day after Thanksgiving; Dec 24 and Jul 3 when Mon–Thu) and a
calendar-aware filter (`regular_end`, `regular_mask`, `regular_bars`, `regular_slots`,
`last_bar_clock`). Every 09:30–16:00 wall-clock filter now goes through it:
`classify` (after-hours 13:00–17:00 on a half day), `asof.trading_days` /
`session_upto`, the replay's session and previous session, the setups harness,
the live setup bots' session, `reversal.median_bar_range`, `daytrade_backtest.py`.
The live clock follows: `session.market_phase` is `closed` from 13:00,
`is_friday_flat` runs 12:45–13:00, and the live day-trade flatten
(`trades._day_trade_due`) is 2 minutes before the day's close (12:58 / 15:58).
The harness and the replay judge a half day on its own 42 slots
(`harness.enough_bars`: ≥ 60/78 of the scheduled bars), the way the live setup bots
already judged coverage, instead of skipping it as "< 60 bars".

**Why:** on 2026-11-27 (Black Friday, 13:00 close) the 5-minute feed kept printing
extended-hours bars until 16:00, and every 16:00 filter read them as regular bars:
the replay walked 75 bars, the harness's half-day skip was fooled, setups traded at
14:05 into after-hours prints (`xfade-dbl-bottom` SNXX, SNDK) and stops were judged
on after-hours prints (SNDQ at 13:00). Live, the radar worker kept marking day trades
on after-hours prices until 15:58, and the Friday flatten at 15:45 came after the
close. The study is in the 2026-11-29 session (why no bot took the 11-27 semis rally).

**Evidence:** algo-gate detection on `private/mbris/half-day-session` vs
`feat/main-safe-merge`: BLOCKED (input change, as intended); frozen probes identical
(200 swing points, 24 bot rules, 68 replay bars, 200 walk-forward points). Fast A/B,
236 ticker-days 2026-09-04 → 2026-11-27: only 11-27 differs; `xfade-dbl-bottom`
−2.46 → −1.81 net R (SNDQ −1.01 → −0.27 at the real close; the 14:05 SNXX trade
gone); whole book +6.32 → +6.97 net R. Replay of 19 tech tickers on 11-27: 5 → 3
trades, the two removed were after-hours entries.

**Not covered:** full-day holidays (the clock still says `regular` on Thanksgiving;
no bars arrive, so no bot acts); the rule-based calendar must be checked against the
NYSE published list each year (pinned 2024–2027 in `tests/test_early_close.py`).

**How we'll know:** next early close is 2026-12-24. The replay of that day should
stop at 12:55, and the live book should show no fill, stop or flatten stamped
after 13:00 ET.

### 2026-11-29 — Murphy gap-fill reclaim added backtest-only; bull flag ruled out (ALGORITHM CHANGE: setup added)

**What changed (code):** `stockanalyzer/setups/gap_fill.py` (`gap_fill_reclaim`,
variant `gfr-2r`), registered in `SETUPS`. It is not in `setup_bots.LIVE_VARIANTS`:
no live bot trades it. The harness, the replay's setups overlay and the A/B pick it
up. The second Murphy candidate, a bull flag, was coded and screened to the same
rule, failed it badly, and was not added (Ruled out above keeps its spec).

**Why:** the user asked why no bot took the 2026-11-27 (Black Friday) semis rally
and for the Murphy setups that would have. That day the semis gapped +3–9%, filled
back to the 11-25 close by 09:45–10:05, held it and trended up. Every live bot had a
reason to stand aside (Gap-and-Go: OR-high break after 11:30 or on rvol 1.0–1.4×;
`rev-trend-*` and `sb-*`: daily trend/bias not up; `rev-strong-*`: the prior close is
not a support candidate, so 1 confirmation; only `xfade-dbl-bottom` took AMD, +1 R).
The two Murphy patterns that fit the day: a filled gap holding the old close as
support (ch. 4, role reversal) and a flag after a vertical pole (ch. 6).

**Spec and pass rule:** in the module docstring (and the bull flag's in Ruled out), written before the first run;
the setup-lab default rule (≥ 8 trades; avg net R > 0 in both halves, without the
best day and on each underlying; then > 0 on the holdout).

**Evidence** (harness, SOXX SMH NVDA AMD AVGO MU INTC SNDK TSM ARM MRVL LRCX AMAT
SMCI SNXX SNDQ NBIZ NBIS; KLAC failed to download for the screen; $0.02/share):

| Variant | Screen: latest 40 sessions | Null (200 reps) | Holdout: 20 before | Verdict |
|---|---|---|---|---|
| `gfr-2r` | +0.45 R, 26 trades / 12 days, halves +0.10 / +0.61, no best day +0.06; < 0 on ARM, LRCX, NBIS | +0.18 ± 0.09, p 0.000 | −0.12 R, 9 / 7 | fails (holdout, per-ticker) |
| `flag-mm` | −0.15 R, 101 / 30, halves −0.56 / +0.23 | +0.27 ± 0.12, p 1.000 | +0.07 R, 69 / 17 | fails |
| `flag-2r` | −0.20 R, 101 / 30 | +0.20 ± 0.10, p 1.000 | +0.08 R, 69 / 17 | fails |

Over all 60 sessions `gfr-2r` is +10.5 R on 36 trades / 20 days, of which 11-27 is
+10.7 R (7 tickers); without that day it is ≈ −0.2 R. An off-repo screen of the same
spec on 46 tech tickers × 60 sessions agreed: −0.03 R per trade on the 26 gap days
other than 11-27. It is a sector-trend-day pattern (09-21, 10-21, 11-27 were the
winning days, each with several names firing), not a per-ticker edge.
Caveat: these numbers were taken before the early-close fix (PR #33) landed, so
the harness judged 11-27 exits on after-hours bars until 15:55; with it, 11-27
ends at 12:55.
algo-gate (detection, `--history fast`) on `private/mbris/murphy-setups` vs
`feat/main-safe-merge`, gap-fill only: BLOCKED (setup added); frozen probes identical;
real-history A/B flags a whole-book **REGRESSION**, +6.32 -> +5.43 net R, all of it the
new `gfr-2r` (8 trades / 8 days on SNXX SNDQ NBIS, 50% win, -0.89 R); every existing
bot and setup unchanged. With the bull flag too it was +6.32 -> -13.27 (flags -9.4 R
each), which is why the flag was dropped. The owner chose to add `gfr-2r` anyway,
backtest-only, to collect evidence on new sessions (H19).

**Ruled out alongside (same study, do not repeat):** relaxing Gap-and-Go's rvol
gate and stretching its window to 12:00 (−0.23 R per trade, 261 trades / 34 days);
a QQQ-above-its-VWAP filter on the gap-fill entry (no improvement).

**How we'll know:** the H19 row. Judge on sessions after 2026-11-27 only.

---

### 2026-12-17 — labels and icons inside the bot-execution functions (no decision change; `[ALGO]` because the pinned functions are edited)

**What changed:** presentation only, in `app.py`, inside eleven functions that
place, manage or mark positions: `_sidebar`, `_radar_body`, `_run_bots`,
`_run_reversal_bots`, `_run_gap_bots`, `_run_setup_bots`, `_virtual_buy_button`,
`_portfolio_panel`, `_live_dashboard`, `_live_mid_frame`, `_polling_section`.
Emoji in labels, headings and toasts are replaced by plain words and Material
icons (`icon=`), dollar signs in toasts are escaped so they stop rendering as
LaTeX, the strategy radios display their label through `theme.plain`, and
`_sidebar` loses its Analyzer / History / Users buttons (the top bar from the UI
redesign replaces them). `tests/test_bot_execution_restore.py` is re-pinned for
`_radar_body`, `_run_bots`, `_run_reversal_bots`, `_sidebar` and the
`_portfolio_panel` mark loop.

**Why it is safe:** for each of the eleven functions, the AST on `main` and the
AST after this change are equal once string literals, `icon=` / `format_func=`
keyword arguments and `theme.md()` / `theme.plain()` wrappers are stripped (and,
for `_sidebar`, the four removed navigation statements). No call, argument,
condition, cadence or statement order that reaches `virtualbook`, `papertrade`
or `swingwatch` differs. `_quiet_price`, `_radar_panel`, `_radar_plan` and
`radar_worker.py` are untouched.

**Gate:** `scripts/algo_gate.py --base claude/busy-fermat-lke713
--confirmed-algo-change` → **PASS: confirmed algorithm change, no regression**.
Static layer flags the eleven functions, as intended. Frozen probes: swing plans
200/200, `_BOTS` table 24/24, replay bars 68/68, walk-forward 200/200, 0 changed.
Full suite 638 passed on both sides. Real-history A/B (`fast`: SNXX, SNDQ, NBIZ,
NBIS, 2026-09-25 to 2026-12-16, 232 ticker-days): 145 → 145 trades, 46% → 46% win,
−10.24 → −10.24 net R, no day differs.

**What it means for the loop:** nothing to measure. No score, gate, threshold,
setup, input or execution rule changed, so there is no baseline reset and no new
hypothesis. If trade counts move after this ships, look elsewhere.

---

### 2026-12-18 — menus rethought: search row, radar managed on the page (no decision change; `[ALGO]` because `_sidebar` is pinned)

**What changed:** where the controls are, in `app.py`.
- `_sidebar` keeps only what shapes the analysis and still returns the same eight
  values from the same widgets (same keys, options, defaults): situation, buy
  price, strategy, pace, live mode, and source / data provider / frame timings
  inside a closed "Settings" expander (widgets in a closed expander still run).
- The ticker box, Analyze and Follow moved to a search row on every page
  (`_search_bar`). Enter in the box analyzes; followed tickers are chips there.
- The radar's add box sits above the radar (`_radar_add_row`, a form that clears
  itself) and each radar card has its own remove button (`_radar_card`).
- `tests/test_bot_execution_restore.py` is re-pinned for `_sidebar` only.

**What could differ for the bots, and does not:** `watchlist.toggle`,
`swingwatch.add` and `swingwatch.remove` are called with the same arguments as
before, from new places. `_radar_panel`, `_radar_body`, every `_run_*` function and
`radar_worker.py` are untouched, so which tickers are scanned, when, and what the
bots do with them is unchanged. Two user-visible timing details: removing a ticker
from its card reruns the app from inside the radar fragment, which ends that scan
tick early (the next one runs 5 seconds later, as after any click); and Enter or
leaving the search box now starts an analysis, where it used to need the button.

**Gate:** `scripts/algo_gate.py --base origin/devel --confirmed-algo-change` →
**PASS: confirmed algorithm change, no regression**. Static layer flags `_sidebar`
only. Frozen probes: 0 changed. Full suite 652 passed (648 on the base; the four
new tests are this PR's). Real-history A/B (`fast`: SNXX, SNDQ, NBIZ, NBIS,
2026-09-25 to 2026-12-17, 236 ticker-days): 146 → 146 trades, 45% → 45% win,
−11.76 → −11.76 net R, no day differs.

**What it means for the loop:** nothing to measure; no score, gate, threshold,
setup, input or execution rule changed.

### 2026-12-18 — `analyze_ticker` analyses on the calling thread (no decision change; `[ALGO]` because `pipeline.py` and `data/providers.py` are inputs)

**What changed:** how `pipeline.analyze_ticker` schedules its work, not what it
computes.
- Before: every timeframe ran `provider.fetch_cached` + `analyze_timeframe` in an
  eight-thread pool, whether or not the bars were already cached.
- After: fresh cached frames are read on the calling thread
  (`BaseProvider.cached`, new: the same key and TTL as the first step of
  `fetch_cached`, never fetches); only the timeframes that need the network go to
  the pool, still through `fetch_cached` and still with the Finnhub batch; then
  `analyze_timeframe` runs on the calling thread, in timeframe order. No pool is
  created when everything is cached and fundamentals are off (the radar's case).

**Why:** the indicator maths is pure CPU, so the pool only added GIL contention.
Measured on five tickers with warm cached bars: 0.47–0.51 s → 0.16 s per ticker
(2.44 s → 0.87 s for the five). The seven timeframes cost 0.17 s sequentially and
0.47–0.55 s in the pool. A cold load still costs about the slowest network call.

**What could differ for the bots, and does not:** the frames come from the same
cache rows or the same `fetch_cached` call; `reports` keeps timeframe order (the
"current price" and `_fallback_quote` read it in order); a failed fetch or a failed
analysis still lands in `errors[timeframe]` with the same text; stale-cache notices
are still written by `fetch_cached`. Checked by comparing all 4,067 values of the
`AnalysisResult` (frames, meta, levels, verdict, quote) for NVDA, AAPL, MSFT, AMD
and TSLA before and after on the same stored bars: identical.
`tests/test_pipeline_fetch_split.py` pins the behaviour (cached route never
fetches, only misses reach the network, reports equal on both routes, a failed
fetch is reported and the rest analysed).

**Gate:** `scripts/algo_gate.py --base origin/devel --confirmed-algo-change` →
**PASS: confirmed algorithm change, no regression**. Static layer flags
`analyze_ticker` and `BaseProvider`. Frozen probes: 0 changed (200 swing plans, 24
bot rules, 68 replay bars, 200 backtest points). Full suite 659 passed (652 on the
base; the seven new tests are this PR's). Real-history A/B (`fast`: SNXX, SNDQ,
NBIZ, NBIS, 2026-09-25 to 2026-12-17, 236 ticker-days): 146 → 146 trades, 45% →
45% win, −11.76 → −11.76 net R, no day differs. The probes and the replay feed
bars to the engine directly, so they do not go through `analyze_ticker`; the
evidence for that function is the value-by-value comparison above and the new
tests.

**Not done on purpose:** `add_indicators` calls `atr` 42 times per ticker; caching
it would save well under 0.1 s and touches the indicator code itself, so it stays.
The first radar paint after a process start also pays one fund-name lookup per
ticker (`setup_bots.market_sign`, ~0.7 s each, then cached for the process) and the
network fetches when the cache is cold; neither is changed here.

**What it means for the loop:** nothing to measure; no score, gate, threshold,
setup, input value or execution rule changed. If a later change makes
`analyze_timeframe` release the GIL (e.g. numba), re-measure before putting it
back in a pool.

### 2026-12-18 — first radar scan of a session warms bars and fund signs side by side (no decision change; `[ALGO]` because `pipeline.py`, `setup_bots.py` and the radar path are touched)

**What changed:** before a browser session's first radar scan only (`_page`, the
branch that shows "Scanning your radar…"), `app._radar_prewarm` runs two things
at the same time:
- `pipeline.prefetch(tracked)` (new): every (ticker, timeframe) whose bars are not
  fresh in the cache is fetched in one pool of at most 8 threads, through
  `fetch_cached` (same rate limiter, validation and stored rows);
- `setup_bots.prewarm_signs(tracked)` (new): the per-process `market_sign`
  lookups (one fund-name read per ticker, ~0.7 s) run in a pool.

`_radar_panel`, `_radar_body`, every `_run_*` function, `analyze_ticker`,
`market_sign` and `radar_worker.py` are unchanged. The scan that follows reads the
cache rows and the `lru_cache` entries it would otherwise have filled itself, one
ticker after the other.

**Why:** after a restart the scan waited for each ticker's network calls in turn.
Measured on five tickers, fresh process, long timeframes cached in the database
and 1D / 5D expired (the usual state after a deploy): 7.1–8.0 s → 5.0–5.5 s for
the first radar run. About 2.7 s of what is left is Python imports paid by the
first visitor after a start (scipy.signal alone is 0.7 s); not changed.

**Measured and not improved:** with the bar cache completely empty the first scan
is 17.5–17.9 s before and after: 36 fetches against the 30-per-minute yfinance
bucket, so the rate limiter decides, not the scheduling. Do not try to "fix" that
by raising the cap without evidence that yfinance tolerates it.

**What could differ for the bots, and does not:** the bars are fetched a second
or two earlier than the scan would have fetched them, by the same call. A fetch
that fails in the warm-up is swallowed and tried again by `analyze_ticker`, which
reports it as before (one extra limiter token in that case). `market_sign` values
are the function's own. Noted, not changed: `fund_sign` returns 1 when the lookup
fails and `market_sign` keeps that for the process, so an inverse ETF met during
a network failure is treated as a normal fund until the next restart (this was
already the case).

**Gate:** `scripts/algo_gate.py --base origin/devel --confirmed-algo-change` →
**PASS: confirmed algorithm change, no regression**. Static layer flags `_page`
(changed), `_radar_prewarm`, `prefetch` and `prewarm_signs` (added). Frozen
probes: 0 changed (200 swing plans, 24 bot rules, 68 replay bars, 200 backtest
points). Full suite 663 passed (659 on the base; the four new tests are this
PR's). Real-history A/B (`fast`: SNXX, SNDQ, NBIZ, NBIS, 2026-09-25 to 2026-12-17,
236 ticker-days): 146 → 146 trades, 45% → 45% win, −11.76 → −11.76 net R, no day
differs. The probes and the replay do not go through the app's first-scan path;
for it the evidence is that the scan code is untouched and the new tests.

**What it means for the loop:** nothing to measure; no score, gate, threshold,
setup, input value or execution rule changed.

### 2026-12-20 — 52-week edge + round number fade, trailed: setup `level_fade` live as a paper bot (ALGORITHM CHANGE)

**Idea (the user's):** a stock at its 52-week / all-time high (or low) that also sits at
a round number ($5 steps for $10–1000, $1 for $5–10, $0.50 for $1–5) pulls back.
Fade it at the level with no confirmation, stop 1–2% beyond, breakeven at +1R, then trail
at support/resistance checkpoints with padding. Worked case: ANT 2026-12-17, prior
all-time high 134.57 + $135, opened 134.45, low 129.97 by 10:20.

**Spec and run:** `algolab/screens/level_fade_2026_12_20/level_fade.py` (docstring =
pre-registration), plan and full tables in `docs/plans/2026-12-20-level-fade-plan.md`.
12 variants: 52w vs 20-session levels × stop 1% / 2% × trail be / pivot / broken.
The underlying is traded both ways (short = inverse ETF in practice), 5-min bars,
$0.02/share, day trade.

**Numbers (52w-s2-broken):** last month (11-19 → 12-18) ANT/SNDK/NVDA 10 trades / 9
days, 70% win, +0.44 R net, halves +0.87 / +0.02, without the best day +0.26, random
null −0.26 (p 0.000). The 12-17 ANT trade replays to +1.08 R with a 1% stop and the
broken-support trail (+0.63 R with 2%). SNDK: 0 trades (67–98 all month, 52w range
27.62–294.30). Holdouts with the rules frozen: SNDK+NVDA before 11-19, 2 trades;
10 large caps × 60 sessions, 17 trades / 16 days, +0.22 R (52w-s1-pivot +0.37 R), null
p 0.000. The 20-session levels lose on SNDK/NVDA (−0.13 to −0.22 R, 17 trades) and win
small on the large caps (+0.09 to +0.12 R, 111 trades / 53 days, shorts +0.29 / longs
−0.09).

**Disclosed fix after the first run:** the pre-registered "opened beyond the STOP = no
trade" filled gaps already through the level with the stop cents away (NVDA 11-20, −2 R
from cost). Changed to "opened beyond the ZONE". With the original rule, the month is −0.31
to +0.18 R (`--open-rule stop`). The holdouts were run only with the fixed rule.

**Verdict:** promising timing (beats random entry everywhere it has n), far too few
independent days to act on. 2% beats 1% (the 1% stop sits in the noise, as with the
reversal stops in H18). Most winners end at the close; the broken-support trail is the
one that books pullbacks. Tracked as **H20**. Related to H14 (crowding at textbook
levels): this says the crowded round-number level is worth *fading*, not avoiding.

**Made live (same day, the user's call: "a new setup to run under test"):**
`stockanalyzer/setups/level_fade.py`, one variant `lvl-52w-s2` (2% stop, the pick), in
`setup_bots.LIVE_VARIANTS`. A 1% stop variant (`lvl-52w-s1`) was built and dropped
before the PR (below). What it needed outside the module:
- `SetupContext.ref_session / ref_daily / ref_leverage`: the underlying an ETF tracks.
  Live, `setup_bots.reference` takes it from the user's ETF links (auto-detected from
  the fund name, or typed in: ANTZ "Tradr 2X Short Anthropic" names no ticker, so it
  needs a user link ANTZ → ANT, −2). A plain stock is its own reference and can only
  take the low-bounce side (the book is long-only); the high fade trades the
  inverse ETF.
- The opening range: setups stay frozen until 09:45 except those marked
  `OPENING_RANGE_OK` (only this one). Most of its fills are in the first minutes.
- The exit: rows open `managed`; `TradeRepository.manage` runs
  `manage.assess_setup_trail` → `level_fade.trail_stop` on the row's completed 5-min
  bars (fill bar from `snapshot["fill_bar"]`), never the gap bot's rules. The harness
  judges with `level_fade.judge_trade`, the same function bar by bar; replay opens the
  rows managed too (it starts at 09:45, so it can't see the earlier fills).
- Harness: `--link ETF=STOCK:LEV` and fund-name detection give ETFs their underlying.

Harness, last 21 sessions, ANT NVDA SNDK + ANTZ NVD SNDQ ANTT NVDL SNXX (links as live):
`lvl-52w-s2` 15 trades / 9 days, +0.17 R net, 60% win, halves +0.15 / +0.19, without the
best day +0.07, random null −0.24 (p 0.010); `lvl-52w-s1` −0.21 R (p 0.30). Thursday
on ANTZ: +0.70 R (s2) / +1.20 R (s1).

**How we'll know:** H20's row: live and replayed sessions after 2026-12-18 only, ≥ 30
distinct days, per side (stock low-bounce vs inverse-ETF high-fade).

**`lvl-52w-s1` dropped (the user's call, after the gate):** the gate's real-history A/B
(12 tickers, 2026-09-28 → 12-18) gave it 4 NVDA trades, −0.79 R, which made the
whole book fall +15.35 → +14.72 R (a regression under the owner's rule); `lvl-52w-s2`
on the same 4 days +0.16 R. A 1% stop sits in the noise here, as the reversal stops
did (H18). Don't bring it back without a materially different spec.

### 2026-12-20 — bot on/off switches in the app (no algorithm change: algo-gate PASS, full suite + full A/B identical)

**What:** the owner can switch any live bot off (and back on) on the Info page, without a
redeploy. Table `bot_switches` (no row = on; Alembic `20261220_01`), module
`stockanalyzer/bot_switches.py`, and one check in `virtualbook.has_open`: a switched-off
bot "may not open", the same gate every entry path already calls (app radar, radar
worker, replay). A person (`me`) is never switched off. Open positions of a switched-off
bot are still managed, marked and closed. The replay's sandbox owner has no switches, so
replays and A/B runs always see every bot.

**Why:** the user wants to pick the active bots live ("allow me to manage and pick active
bots and switch off") instead of editing `LIVE_VARIANTS` / `RETIRED` and redeploying.

**What it means for the loop:** with every switch on, nothing changes (gate: 0 probe
flips, A/B identical). A switch is a data-collection decision, not evidence: a bot
switched off stops adding sessions to its hypothesis row (H8–H20), so its keep/kill rule
takes longer to reach. Retiring a bot for good is still a code change (`traders.RETIRED`
and removing it from the live lists) in its own `[ALGO]` PR.

### 2026-12-20 — app balance and statistics count only the bots that exist now; bot switch history and added dates (`[ALGO]` by the gate's rule; no decision change)

**What:** the app's portfolio balance and statistics (header line, bottom line,
"Algorithm evidence", per-bot report card, month table, score-band and setup tables,
the idea-level "Algorithm correctness" and the trade history) now count only current
traders (`traders.is_current`:
registered and not retired). Retired bots' trades are **not deleted**: they stay in the
book, in exports and in `algolab/analyze.py`, and the app shows them apart under
"Retired bots" (added and retired dates, their results, their closed trades, and the managed-vs-fixed
Gap-and-Go A/B that needs `bot-gap-fixed`). Each bot now has an added date
(`traders.ADDED`), and every on/off flip is logged in `bot_switch_events` (Alembic
`20261220_02`), shown as a status ("off since …") and a switch history on the Info page.

**Why:** the owner wants the headline numbers to judge the bots that run today:
retired `bot-gap-fixed` / `bot-BRK` (−$843 together) were dragging the "All traders"
line for bots that no longer trade.

**For the loop:** nothing changes in what bots do (algo-gate PASS). When judging a bot
by its switch history, a bot that was switched off for part of the period simply has
fewer sessions; it is not penalised. The full history, retired bots included, is
still what `algolab/analyze.py` reports, so old learnings can be re-checked.

### 2026-12-23 — two scored twins with a sector signal: `bot-gap-score`, `xfade-score` (`[ALGO]`)

**What:** a scored copy beside `bot-gap-mgd` and `xfade-dbl-bottom`: same entry, stop, target
and exit, judged once when the original opens. Weak score = no trade, medium = $1,000,
strong = $2,000. Score = the swing score's market checks (`scored_bots.conditions_at`) plus
the sector's push, −8 to +8 points (`sectors.read`: SOXX for NVDA/AMD/MU/INTC/SNDK,
CRWV + IREN for NBIS; ETFs through their link, sign flipped for inverse funds). No other bot,
the swing score or the radar signals change. Missing sector data = 0 points.

**Why:** the owner's idea: a sector pushing the trade's way should count about as much as
ADX, more when the push is stronger.

**Evidence (`algolab/screens/sector_weight_2026_12_23/ab.py`):** none in favour yet, see H21.
Cut-offs came from how scores are spread, before any result was seen; do not refit them on
these 60 sessions.

**Traps found on the way:**
- The app's swing score is capped at 40 when the swing target is under 3%. That is about half
  of all day-trade entries, so it can't size a day trade as it is.
- A resting order fills inside a bar. Scoring that bar, or the 30-minute bar around it, sizes
  trades on their own first move. Only bars closed before the entry count.

**How we'll know:** H21's row. Compare in R and per $1,000 invested; total dollars mix the
score's skill with the doubled stake.

---

### 2026-12-23 — a bot enters only when the target pays for the $5 fee; P&L net of the fee (ALGORITHM CHANGE)

**What:** the owner pays $2.50 per order, $5 per round trip, whatever the size, and wants
no trade whose profit at target is not meaningful after it. `costs.entry_check`: the
profit at target minus $5 must be at least 2× the fee (`MIN_NET_TO_FEE`), i.e. ≥ $15
gross / $10 net, a target ≥ 1.5% away on the $1,000 stake. Enforced for every bot in
`virtualbook.open_position` (app, radar worker, replay); a refusal does not use up the
bot's one entry of the day. The setups harness (`--no-cost-gate` for the raw edge),
`daytrade_backtest.py`'s reversal sweep and the broker router (on the real order's
size) apply it too. Manual buys are warned, never refused. `trades.fee_usd` (Alembic
`20261223_01`) records the fee and booked P&L ($ and %) is net of it; rows opened before
keep fee 0 and their gross P&L. `ACCOUNT_FEE` goes from $3 to $5.

**The 2× was set before any result was seen**, not tuned. Minimums on the same data
(setups harness, 12 tickers, ~60 sessions to 2026-12-22, $1,000 stake, after the fee;
no linked-ticker rule):

| Minimum net / fee | Trades | Total $ | $ / trade |
|---|---|---|---|
| no gate | 380 | −1,579 | −4.16 |
| 0× | 337 | −1,326 | −3.94 |
| 1× | 238 | −846 | −3.56 |
| **2×** | **171** | **−631** | **−3.69** |
| 3× | 124 | −540 | −4.36 |
| 4× | 98 | −322 | −3.28 |

**Read this honestly:** the gate loses less mostly by trading less. The average trade
barely moves, so it is a cost filter, not an edge. After a $5 fee every setup but the
backtest-only `gfr-2r` (22 trades, +$5.12 each) loses money on that sample.

**Real-history A/B** (algo-gate `fast`: SNXX SNDQ NBIZ NBIS, 2026-09-30 → 12-22): 144 →
113 trades, whole book −13.58 → −9.22 R. Only the double bottom changes, because its 1R
target is often under 1.5%: `xfade-dbl-bottom` 77 → 51 trades, −1.60 → +3.42 R;
`xfade-chop` 21 → 16 trades, **+0.61 → −0.05 R, a regression under the owner's per-bot
rule** (5 trades). R there leaves the $5 out; with it, `xfade-chop` goes −$110 → −$87.
Frozen probes and the walk-forward backtest: identical.

**For the loop:** H8 and H15 now collect only double bottoms with a ≥ 1.5% target; judge
them on sessions after this change apart from earlier ones. Never pool `pnl_usd` /
`pnl_pct` of rows with `fee_usd` 0 and 5 without putting them on one basis.

**Not changed:** exits. The +1R "breakeven" stop still covers only the $0.02 spread, so
a breakeven exit now books about −$5. `level_fade` has a nominal 10R target (its trail
exits), so the gate never binds there.

**How we'll know:** on sessions after 2026-12-23, `$ / trade` of the bots' net P&L beats
the harness's `--no-cost-gate` run of the same sessions at ≥ 100 distinct ideas. If the
refused trades would have made money after the fee there, lower or drop the minimum.

---

### 2026-12-27 — early double-bottom entry: the earlier entry helps a little, the neckline target does not: `xfade-early-1r` live on paper (ALGORITHM CHANGE)

**Why:** the owner asked, after the ANTQ loss of 2026-12-23, for a quicker entry with a
nearer target and maybe a tighter stop. One trade prompted it, so it is not evidence.

**Spec, set before the first run** (`setups/double_bottom.py`): buy the close of the bar
after P2 (its higher low is what makes the bottom visible). `xfade-early`: stop under the
lows, target the neckline. `xfade-early-tight`: stop at 2/3 of that distance.
`xfade-early-1r`: usual stop, 1R target, the control that isolates the entry. The 1R
minimum applies. Only the control was added to the code; the other two were removed after
this run. `find_entry` was split in two (`find_bottoms`); its rules are unchanged.

**Result** (12 tickers fixed before the run: SNXX SNDQ NBIZ NBIS SNDK NVDA AMD INTC MU TSLA
PLTR SMCI; 60 sessions 2026-10-01 → 12-24; fee gate on; net R after $0.02/share, $ per
trade on $1,000 after the $5 fee):

| Variant | Trades / days | Win % (after fee) | Net R | Halves | Best day out | Null p | $ / trade |
|---|--:|--:|--:|---|--:|--:|--:|
| `xfade-dbl-bottom` | 94 / 39 | 49 | +0.05 | +0.24 / −0.10 | −0.03 | 0.045 | −1.95 |
| `xfade-early` | 32 / 23 | 28 | +0.04 | +0.78 / −0.40 | −0.22 | 0.335 | −3.66 |
| `xfade-early-tight` | 39 / 27 | 33 | +0.08 | +0.40 / −0.15 | −0.05 | 0.185 | −3.77 |
| `xfade-early-1r` | 50 / 25 | 56 | +0.18 | +0.30 / +0.04 | +0.13 | 0.015 | +0.63 |

**Read this honestly:**
- Without the fee gate `xfade-early` lost $7.43 a trade on the 73 of its 100 entries whose
  neckline never broke. That is what the neckline wait avoids, and one winner hides it.
- The gate shapes the neckline variants: they need a neckline both ≥ 1R and ≥ 1.5% away,
  so they keep entries hugging the low (median stop 0.8–1.1%), and 59–67% are stopped.
- `xfade-early-1r` is the control, so picking it is picking after the fact. Its clustered t
  is 1.1, its 20-session holdout has 5 trades, and it is not > 0 on every ticker. It has
  not passed the rule.

**Against the current bot, nothing here is significant.** Resampling days, $ per trade minus
`xfade-dbl-bottom`'s: `xfade-early` −1.71 (95% −13 to +10), `-tight` −1.83 (−12 to +8),
`-1r` +2.58 (−6 to +11). So "worse" is not proven for the first two, nor "better" for the third.

**Overlap:** the early bot and `xfade-dbl-bottom` often buy the same pattern at two prices.
The book gives them separate `cohort_id`s, so compare them by ticker-day and never add their
trades up as independent ideas.

**Versions of a setup** (`traders.py`, "Names"): the name prefix is the setup, `BASED_ON` is the
bot a version came from, and the Info tab lists the versions together. Rules are frozen once a
bot trades; an optimization is a new name.

**Gate** (`--history fast`, SNXX SNDQ NBIZ NBIS, 2026-10-02 → 12-24): 148 trades of the existing
book identical (+2.40 R); `xfade-early-1r` adds 30 trades / 22 days, 63% wins, +5.90 R, +$2.31 a
trade after the fee. Same period as the screen above, so it is not a second confirmation.

**How we'll know:** H23's row.

---

### 2026-12-29 — Gate measurement review on 64ef514

Local research candidate. Repair the forming 30-minute bar from known five-minute
prints. Reprice simulated fills with the original stop, actual share count,
round-trip broker fee and execution estimate. Preserve native and modeled results
separately. Compare paired dollars per session including quiet dates, report signed
ETF groups and require review for missing evidence or declines hidden by trimming.
Use --history full --all-days for broad comparisons. A regression pass does not
authorize trading. No live entry thresholds, broker wiring or bot switches changed.

The prior early double-bottom screen reproduced +$0.63 per $1,000 trade after
commission, falling to -$0.42 after execution drag. The same dates are not a
holdout. Corrected measurement needs fresh prospective data, aligned ETF references
and executable fills before making any promotion claim. Keep H20, H21 and H23 open
under their existing dates. See docs/bot-audit-64ef514/README.md.

**Same day, accounting (no decision change).** Net profit now means the same thing everywhere:
raw fills, less the fee, less the modeled spread and slippage, each once (`docs/accounting.md`).
Reports had been calling "net + fee" the result before costs, which hid the drag inside it.
`analyze.py` added $0.02 back to exits that never had it taken off, and its net R left the fee
out. Its cost table is now an explicit normalized comparison beside the booked dollars.
Trades booked earlier keep their P&L. Their net has paid fewer costs, so never read an older
bot's booked average against a newer one's: compare the normalized columns.

**Same day, execution (this one changes decisions).** The note above says no live entry
threshold changed. That is still true, but the branch now also changes when and at what
price bots trade: fills only from a fresh quote after the signal, gapped stops at the real
price, exits before entries, day trades sold at 15:55, one position per underlying, exchange
holidays, and no fills or level reads from bars that were not finished. Full list and
status: docs/bot-audit-64ef514/checkpoint.md. Why: earlier replays could buy at a price that
had already gone by. It worked if live fills match the replay's next-open fills on the same
signals; judge the bots again only on trades opened after it ships, never against their older
averages.

**What it did to the replay** (SNXX, SNDQ, NBIZ, 2026-10-27 to 12-23; docs/bot-audit-64ef514/attribution.md).
The old code reported +$1,386 on 130 paper trades. Paying every cost leaves +$642. Fills that could
have happened leave +$425 on 113 trades. The cost step is certain. The fill step (−$217) hangs on one
SNXX trade on 2026-11-05 that was bought $1.92 under the first price available after its signal;
without that date it is +$132. So do not read it as "the fixes hurt the bots". Too few dates to
judge any bot, and the sessions were already known.

**Same day, the rest of the fix plan** (docs/bot-audit-64ef514/fix-plan.md, status table).
Decision inputs that changed again: the app takes no reversal entry outside the session, level
fade can fire from 09:30 in the replay and harness as it does live, a quote without a time is
refused, and a portfolio bot no longer stops at one missing bar. `SwingPlan.vetoes` names the GO
gates a plan failed; it is information only.

**`bot-70` can never trade.** A plan is actionable only when it is GO or waits for a breakout, and
`bot-70` wants an actionable plan that is neither. Its empty record says nothing about score 70.

**Five shadows, frozen today** (`algolab/shadows.py`; they trade nothing):

| Shadow | Parent | The one changed rule |
|---|---|---|
| `shadow-gap-clock-volume` | `bot-gap-mgd` | Break volume against the same clock time of the last 20 sessions |
| `shadow-rev-trend-regular` | `rev-trend-confirm` | Day card from regular-session bars only |
| `shadow-rev-strong-regular` | `rev-strong-touch` | Day card from regular-session bars only |
| `shadow-rev-strong-volstop` | `rev-strong-touch` | Volatility stop, without the other rules of `rev-strong-vol` |
| `shadow-swing-near-miss` | `bot-70` | Score 70+ and stopped only by soft gates |

**How we'll know:** sessions from 2026-12-29 on only. Read a shadow after 30 dates on which it and
its parent differ, not before, and judge the five as one family (Holm), because the best of five
looks good by chance. A shadow that wins becomes a new bot in its own `[ALGO]` change.

### 2026-12-30 — Review of phases 1 to 3 implemented: prices, funds, broker exits, statistics (ALGORITHM CHANGE, on paper only)

Source: docs/bot-audit-64ef514/astra-opus-review.md. No scoring rule, threshold or switch changed, but
some scores do, because the RSI they read was wrong. The broker router is still connected to nothing.

**What decides differently now:**

- **Funds.** Yahoo files the new funds ANTC and ANTQ as ordinary shares, so the app read their own
  chart instead of ANT's and could hold both opposites. They are now recognized by name. Index
  funds (SOXL, TQQQ) read their levels from the plain fund. A failed lookup is tried again, and
  until a ticker is known, setups that need the underlying stand aside. Expect more signals on
  these funds and none on unknown ones.
- **Prices and time.** A price older than the last one acted on is skipped. Each decision reads its
  own clock; with many tickers the last one used to run on a time minutes old.
- **RSI** is unknown while it warms up (it read 100) and 50 on a flat price. A real reading of 0
  counts as 0, not as missing. **This moves scores:** the false 100s produced "bearish RSI
  divergence" on short frames. On the frozen data 8 of 200 plans score 3 to 6 points higher, and
  among 200 stress points 9 scores move (O 67 → 40, INTC 44 → 55) and 2 plans no longer arm a
  breakout. No bot decision flipped in the 200 plans.

**What is counted differently, without changing a decision:**

- **Idea** is now underlying + direction + setup + signal time (`idea_id`), not exact prices. Older
  idea counts were too high: a 2x fund and its stock on one signal were two ideas.
- **Range of a win rate** counts days. The old 95% range held the truth 72% to 85% of the time when
  ideas of a day moved together, the new one 94% to 99%.
- **Journal:** the open is judged first, so a gap through the stop costs the gap. Alerts already
  final keep their result.
- **Gate:** correct and better are two questions (docs/algo-gate.md). A declared correction is no
  longer held because history earned less with it; the cost is printed first instead. Merging is
  still the owner's decision.

**The significance test was wrong.** The block bootstrap said "p under 1%" on 4.5% of worthless
30-date comparisons. Groups of 5 sessions with a Student t say it 0.5% to 1.6% of the time. A
"significant" replay result from before today may be weaker than it looked: rerun it.

**How often the new verdicts are wrong** (`python algolab/calibrate.py --runs 2000`, invented results):

| Truth, 120 sessions | Shadow verdict says "better" | Gate says "improvement" |
|---|---:|---:|
| No effect | 0.1% to 2.9% | 0% to 2.6% |
| +$5 a session | 95% to 99.9% | 92% to 99.6% |
| +$2 a session | 19% to 31% | not measured |
| Differs on only 20% of dates | inconclusive, about 86% | |

So a small real edge will usually be missed. That is the price of not promoting noise.

**The shadow design is replaced before any result** (supersedes "judge the five as one family" and
the 30-date rule of 2026-12-29). `DESIGNS` in `algolab/shadows.py` fixes everything in advance:
`shadow-gap-clock-volume` and `shadow-rev-strong-volstop`; SNXX SNDQ NBIZ ANTC ANTQ SOXL; 2027-01-04
to 2027-06-30; at least 30 changed dates; at least $1 a session; read once, at the end. The two
were chosen for how often they differ from their parent (6 and 9 of 20 sessions to 2026-12-23).
Their profit there was not looked at. With that spread the test finds an edge of $8 and
$5 a session at least 85% of the time, and usually misses smaller ones. The other three shadows can still be run, as exploration only.

**R misleads on tiny stops.** In the small replay one trade lost $6.82 and that was -8.35 R, because
its stop was a few cents away. Read dollars beside R before calling a setup broken.

**The frozen backtest looks better, and that is not an improvement.** It went from 32 trades at 75%
wins to 26 at 88%. Four of the six that left were "bought" above their own target and "sold" at the
target, for -5% to -17%. The other two are the plans that no longer arm.

**Open, not changed: RSI on the 1-month frame sees only 22 daily bars.** That is too few for a
Wilder average to settle. Over 7,442 frozen stock-days it is 8.8 points from the RSI of the full
history (median), and it disagrees on overbought or oversold on 24% of days. PLTR on 2026-03-09 read
84 instead of 60. The score, the divergence signals and the "not overextended" check read it, live
and in the replay alike. Computing indicators on a longer history and then cutting the frame would
fix it. That changes scores broadly, so it needs its own `[ALGO]` change and a replay.

**ANTC is barely testable:** none of its 21 sessions had complete 5-minute bars, ANTQ had 9. The
replay leaves such days out on both sides and lists them.

#### Same day, second part: does the replay trade like the app?

Checked with `scripts/live_parity.py`: the radar worker's own code run through 40 past sessions (SNXX,
SNDQ, NBIZ, SOXL) and compared trade by trade. Table and method: `docs/replay-parity.md`.

- **Setups match.** 29 of 29 trades had the same bar, stop, target and exit reason. A setup may be
  studied on the replay.
- **Reversal bots do not.** 1 of 16 matched. The worker lost $101 where the replay earned $14. Live
  they buy a touch inside a bar; the replay sees only how the bar ended. **Every earlier replay or
  screen result of a `rev-*` bot is unreliable**, the `rev-*-vol` choice of 2026-11-26 included.
  The registered `shadow-rev-strong-volstop` has the same fault: its report says so, and it should be
  dropped or its parent changed before 2027-01-04.
- **Gap bots** take the same signals one or two minutes earlier, at 0.2% to 0.4% another price.
- **A paper stop costs a little more than the replay says:** the worker looks every 30 seconds. $11 over
  seven stops, one of them $7.

**One account of $10,000 for all bots, two months** (SNXX, SNDQ, NBIZ, SOXL, 2026-10-29 to 12-28, 38
sessions, every day replayed; `docs/accounting.md` has the rules):

| Bots | `64ef514` net $ | Now net $ | Now, worst fall $ | Fills | Refused |
|---|---:|---:|---:|---:|---:|
| Finished-bar bots | -276.75 | **-253.81** | 374.12 | 55 | 55 |
| All live bots (not reliable) | -218.48 | -251.42 | 385.18 | 79 | 77 |

That is -$6.68 a session, give or take $11.83. **Nobody has shown that these bots earn money, or lose it, or
that the new version trades better** (+$0.60 a session, give or take $6.36). `xfade-dbl-bottom` alone
is -$289 before the account refuses anything. Half the orders are refused, nearly always because the
account already holds that fund: the bots ask for the same trade.

**What decides differently because of it:**

- **Live charts.** The app kept its 6-month chart for 6 hours, the yearly one for 12, the weekly one for
  24, and their "today" with them, so the guards judged the morning's price all afternoon (up to 18% off
  on SNXX and NBIZ). Today's part now comes from the 5-minute chart at every look. In 31 sessions
  this changed 4 reversal trades, and no setup or gap trade.
- **Unknown funds.** A bot refuses a second position while it is not known what both follow.
- **Scored bots** see two and five trading days, not calendar days. On a Monday Friday was missing.

**What only the replay numbers feel:** those same trading days, two charts it lacked (year to date, 5
years), older sessions with their full 6-month and yearly charts, and an entry later inside the bar
when the open is refused but the bar comes down to an acceptable price, as the live bot does.
Older replay results are not comparable with new ones.

**Open, not changed.** (1) Should the gap and reversal bots decide on finished bars? Tried on the 40
sessions: the gap bots then take exactly the replay's signals. The reversal bots take 4 of 5 and add 4
of their own, because they also compare the price of the moment, not the bar's close, with the
support. They need both changes before a replay can judge them. (2) In the first days of January the year-to-date chart has one to three
bars and can read fully bullish or bearish, about 8 points of the investor score. (3) Nothing here was
compared with the trades the NUC really booked.

**How we'll know it worked:** (1) no two funds on one stock are held together; (2) live fills on
ANTC, ANTQ and SOXL match the replay's fills on the same signals; (3) the registered shadows give
one verdict after 2027-06-30. Judge bots only on trades opened after this ships.

### 2026-12-30 — Follow-up review of e9cbcaa, execution and gate only

The [review and next cycle](../docs/bot-audit-64ef514/next-cycle.md) supersedes the shadow
verdict expectation above. Gap and reversal shadows retain their registrations and remain
exploratory until live timing is reproducible. A matching signal can hide a different exit.
Record the price and dollar differences. Use completed-bar account results for the improvement
check and require evidence from tests that actually passed.

The four-fund cache reproduces −$253.81 on 38 usable dates at bot stakes. Only 18 of 121
first signals clear the separate $300 default order and fresh $30 risk screen. Do not infer
router results from the bot-stake account. In simulated recovery a missing entry record could
falsely mark a ten-share position closed after its stop was canceled. Persist an emergency
and reconcile before retrying. No setup or live deployment changed.

### 2026-12-30 — Answer to the follow-up review: capacity before setups

Details: [next-cycle-response.md](../docs/bot-audit-64ef514/next-cycle-response.md). No live bot
decides anything differently because of this entry.

- **The replay's shared account and the real broker router agree on all 121 orders** (four funds, 38
  sessions, `scripts/account_check.py`). Refusals match by reason too.
- **Account limits decide more than the setups do.** At $300 per order and $30 a day the router takes
  8 of 121 orders; 103 don't pay the fee. A setup result at $1,000 says nothing about such an account.
  Fix the owner's limits before any setup experiment. Do not choose limits from this sample.
- **`xfade-early-1r`:** in 27 of 37 entries the neckline is nearer than the target. A rule that wants
  that room to pay the costs would keep 13 of 32 at the bots' stake and none at $300. Counted without
  reading results. It needs about 81 new sessions to reach 30 changed dates.
- **Which bots a replay may promote:** only those seen to trade like the worker at least five times
  (`xfade-dbl-bottom`, `xfade-score`, `xfade-early-1r`). "No known mismatch" is not a match.
- **Both registered shadows can't give a verdict any more** (gap and reversal read the unfinished bar).
  Correction to the entry above, which said the gap shadow could stay.

**How we'll know it was right:** `account_check.py` keeps reporting 0 differences after changes to
either side, and the live trades agree with the replay on new `xfade-*` signals.

### 2026-12-30 — What an improvement claim must prove (gate only, not executed yet)

Details: [gate-evidence-report.md](../docs/bot-audit-64ef514/gate-evidence-report.md). No bot, setup or
parameter changed. **None of this code has been run yet**: the points below follow from reading it.

- **The five-match rule of the entry above is withdrawn.** Five matches leave room for the replay to be
  wrong on 45% of the trades, and the counts stayed valid after any edit of the bot. A claim now needs a
  file bound to code, bars and sessions, with 29 independent signals and no trade that differs. No such
  file exists, so **no bot can be promoted from a replay today**.
- **A registration date proved nothing.** The rule must be committed and pushed before its first judged
  session. All sessions up to today are selection data.
- **One bar late counted as the same trade** (390 seconds), and 0.25% of the price can be over 0.1 R.
  "29 of 29" was measured that way and has to be measured again.
- **"All 121 orders agree" compared taken, refused and the reason, not shares, cash or cents per order.**
  Nor could it see a fault in code that both programs share. Fills were always the replay's own.

**How we'll know it worked:** the negative controls in `tests/test_algo_evidence.py` pass, and the first
real parity file either proves a bot or names the trades that differ.

### 2026-12-30 — Corrections to the entry above (gate only, not executed yet)

No bot, setup or parameter changed.

- **29 signals are a floor for coverage, not 95% confidence.** Signals of one day move together.
- **A session with one minute bar counted as seen.** Now one missing minute holds the parity file. Illiquid
  funds may never reach that, so look at which minutes are missing before planning on a bot.
- **A test that can't run on the old code proves no repair.** Neither does "0 orders differ" prove equal
  dollars: half-cent entries cost the broker's side $0.29 on December 9.
- **After a freeze, a changed rule needs new sessions. A repaired measuring tool needs a new measurement.**

**How we'll know it worked:** the paired controls in the three test files pass, and the first parity run
says how many sessions of SNXX, SNDQ, NBIZ and SOXL have every minute.

### 2026-12-30 — Archive, trace, account and drift checks (gate only, last fixes not executed yet)

No bot, setup or parameter changed. An improvement now also needs an independent account check and a gain
larger than the dollars by which worker and replay differ. Corrections need neither.

- **28 failing tests were one gate fault, not old fixtures.** The gate overwrote the independent account
  check with the replay's own account. Look for the fault in the gate before editing a fixture.
- **Bars are now collected, not replaced.** 29 signals don't fit into Yahoo's 30 days of 1-minute bars, so
  `live_parity.py load` has to run at least every three weeks.
- **Drift is averaged over all exits.** Stops slip more than targets. Look at them apart once there are
  enough, before trusting a gain that rests on stops.

**How we'll know it worked:** the five test files in the
[report](../docs/bot-audit-64ef514/gate-evidence-report.md) pass, and one replay goes through account check
and verdict in one piece.

### 2026-12-30 — Drift per exit, older disputed bars, first parity runs (gate only)

No bot, setup or parameter changed. The five test files of the entry above passed (200, run by Astra). The
code of this entry has not been run yet.

- **An average over exits hides the rare one.** 29 exact targets and one stop that slipped 0.2 R gave
  0.02 R a trade, for stops too. Each exit is now charged by its own kind, at the widest gap seen.
- **A disputed bar from before the window counts too.** The first session reads years of older bars.
- **Real minutes, December 4, SNXX and SNDQ:** six trades on the same signals with small dollar
  differences, and one losing `rev-strong-touch` trade that only the worker made. Nothing is promoted.
- **NBIZ has no session with every minute** in the bars fetched for December 3 to 30. While that rule
  stands, it can't be parity evidence, and neither can the `etf` universe, which contains it.

**How we'll know it worked:** the tests named in the report pass. Then count how often downloads disagree
and how far real stops slip before loosening either rule.

### 2026-12-31 — Closed doors in the app and the worker's shutdown (ALGORITHM CHANGE, on paper only, not executed yet)

No setup, score, threshold or stake changed. The app's callers already passed a price and a phase, so no
different entries are expected.

- **An unknown phase or price is not permission.** `_run_bots` and `_run_reversal_bots` listed the phases
  that block, so a call without one could enter, at the plan's price. They now name the phase that allows.
  The app's setup bots also stand aside outside the session, as the worker's do.
- **The worker gave up its lease while its protection thread could still mark.** It now waits for the pass.
- **Cancelling an armed order never sells.** If the order filled meanwhile, the position stays open.
- **A known broker commission** changes only by a person's correction, which keeps the old amount.
- **Radar removal stops trailing.** The protection pass services stops, targets and the close. A managed
  bot's stop is no longer tightened once its ticker leaves the radar. Open, not changed.
- **200 drifted golden plans, two causes found by reading the code:** the new `vetoes` field on every plan,
  and the RSI warm-up fix of 2026-12-30 on some. Compare old fields apart from new ones, or one harmless
  addition hides the plans whose score moved.

- **Reviewed the same day:** Astra ran 187 focused tests (passed, 2 skipped) and `ta_drift.py` (exit 0), and
  accepted the seven execution changes and the RSI correction. All 200 plans gained `vetoes`, 52 changed
  another field, and none still differed with the old RSI. The scores moved: AAPL conviction 94 to 97, CRCL
  47 to 50. Scores from before the RSI fix do not compare with later ones.
- **An indicator that is still warming up must read as unknown.** RSI 100 in the warm-up made a later, higher
  high look weaker, so it could invent a bearish divergence.
- **New pins and goldens come from a script that accepts only the reviewed difference.** `repin.py --write` and
  `ta_drift.py --freeze` have not run yet; six pins and the golden stay red until then.

**How we'll know it worked:** the tests listed in
[pinned-functions.md](../docs/bot-audit-64ef514/pinned-functions.md) pass on SQLite and PostgreSQL, and
`docs/bot-audit-64ef514/ta_drift.py` exits 0. The full minute algo gate has not run: the hold stays.
