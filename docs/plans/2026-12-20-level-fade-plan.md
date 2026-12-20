# Plan: fade the 52-week edge at a round number, then trail the pullback

Date: 2026-12-20 · Status: **live as paper bot `lvl-52w-s2`** (setup
`stockanalyzer/setups/level_fade.py`; see §8)
Screen: `algolab/screens/level_fade_2026_12_20/level_fade.py`; trades are in
`trades.csv` (last month), `trades_holdout_old.csv` and `trades_holdout_breadth.csv`.

## 1. The idea (the user's, 2026-12-20)

A stock running into its **52-week high** (or all-time high) that is also at a **round
number** tends to pull back, and one falling into its **52-week low** at a round number
tends to bounce. Trade the pullback at the level itself, with no confirmation candle.
Stop 1–2% beyond the level. Trail: move to breakeven once the trade has paid for its
risk, then tighten at support and resistance checkpoints, with some padding.

Worked example: **ANT (Anthropic) on Thursday 2026-12-17.** The previous all-time high
was 134.57 (12-16), next to the $135 round number. ANT opened at 134.45, touched 135.15
in the first 5 minutes, fell to 129.97 by 10:20, and buyers came back around 10:40.

## 2. The rules as coded

| Item | Rule |
|---|---|
| Levels | Measured on the **underlying stock** (never the ETF). 52-week high / low from daily bars strictly before today. A stock listed less than a year ago uses its whole history (ANT: all-time since the 11-19 IPO). |
| Round number | Step $5 for a $10–1000 stock, $1 for $5–10, $0.50 for $1–5. The nearest round number must be within **1.5%** of the extreme. Zone = [min, max] of the two. |
| Side | At the high: **short** (in the repo, a long in the inverse ETF). At the low: **long**. |
| Entry | Resting order **0.2% before the zone**: short at zone_low × 0.998, long at zone_high × 1.002. No confirmation. If the session opens inside the zone, the trade fills at the open. If it opens beyond the zone, the level is already broken and there's no trade. New entries 09:30–15:00 only, one per side per ticker per day. |
| Stop | 1% or 2% beyond the far side of the zone. Because the zone has width, the real risk is 1.3–3.7% of price (median about 2%). |
| Trail, step 1 | When open profit reaches **+1R**, the stop moves to the entry price (breakeven). |
| Trail, step 2 | Tighten only. Three versions were tested: **be** (breakeven only, hold to the close); **pivot** (beyond each new confirmed 5-min swing high for a short, swing low for a long, + 0.3% pad); **broken** (when a 5-min bar closes through a session swing low, that broken support becomes the short's stop + 0.3% pad; long mirrors it). |
| Exit | Stop or trail, otherwise the 15:55 bar close. Day trade only. |
| Cost | $0.02/share round trip on the underlying. |

A secondary level set was tested with the same rules: the **20-session** high/low
instead of 52 weeks, to see whether the 52-week part matters.

## 3. Thursday 12-17 replayed (ANT, 52-week, 1% stop)

| Trail | Fill | Path | Result |
|---|---|---|---|
| be | short 134.45 at the 09:30 open, stop 136.35 | +1R at 09:40, stop to 134.45; back to 134.45 at 11:25 | 0.0R |
| pivot | same | breakeven at 09:40; first post-entry swing high only at 10:55 → stop 133.73 | +0.38R (11:20) |
| **broken** | same | breakeven at 09:40; 10:00 closes under the 132.00 swing low → stop 132.40 | **+1.08R (10:45)** |

The **broken support** trail matches what you did ("sold once it started to gain
buyers again"). With one trade a day, the afternoon retest of 135 (which broke out to
139.89) is never taken; a second entry there would have been stopped.

## 4. Backtest: last month (2026-11-19 → 12-18, ANT / SNDK / NVDA)

**SNDK never qualified.** All month it traded 67–98, far from its 52-week high (294.30)
and low (27.62), so the 52-week rule gave no trades. ANT produced 6 trades and NVDA 4
(NVDA made new 52-week lows near $125 and $120).

| Variant (52w) | n / days | win | avg net R | total R | 1st half / 2nd half | without best day | random-entry avg (p) |
|---|---|---|---|---|---|---|---|
| s1-be | 10 / 9 | 30% | +0.01 | +0.07 | +0.11 / −0.10 | −0.13 | |
| s1-pivot | 10 / 9 | 50% | +0.21 | +2.09 | +0.44 / −0.02 | +0.07 | −0.34 (0.01) |
| s1-broken | 10 / 9 | 50% | +0.20 | +1.97 | +0.39 / +0.00 | −0.10 | (0.015) |
| s2-be | 10 / 9 | 50% | +0.33 | +3.29 | +0.76 / −0.11 | +0.02 | (0.005) |
| s2-pivot | 10 / 9 | 70% | +0.27 | +2.70 | +0.60 / −0.06 | +0.18 | (0.000) |
| **s2-broken** | 10 / 9 | **70%** | **+0.44** | **+4.42** | +0.87 / +0.02 | +0.26 | −0.26 (0.000) |

20-session levels over the same month: 6 trades, −0.30 to +0.02R. The 52-week part
matters here.

Every trade (s2-broken): NVDA long 11-19 −1.0; ANT long 11-25 +1.39; ANT short 12-04
+2.06; NVDA long 12-11 +0.82; ANT short 12-14 +1.07; NVDA long 12-14 −0.45; ANT short
12-15 +0.12; NVDA long 12-16 +0.80; ANT short 12-17 +0.63; ANT short 12-18 −1.0 (ANT
then ran to 156).

## 5. Out-of-sample check (rules frozen before these runs)

| Data | Variant | n / days | win | avg net R | halves | random-entry avg (p) |
|---|---|---|---|---|---|---|
| SNDK + NVDA, 40 sessions before 11-19 | 52w (all) | 2 / 2 | 50% | +0.08 to +0.19 | | not significant |
| | 20d | 17 / 15 | 24–41% | −0.12 to −0.22 | both < 0 | |
| 10 large caps (AMD MU AVGO TSLA META AAPL MSFT AMZN GOOGL INTC), 60 sessions | 52w-s1-pivot | 17 / 16 | 76% | +0.37 | +0.27 / +0.45 | +0.13 (0.000) |
| | 52w-s2-broken | 17 / 16 | 76% | +0.22 | +0.17 / +0.26 | +0.06 (0.000) |
| | 20d-s1-pivot | 111 / 53 | 51% | +0.11 | +0.14 / +0.08 | −0.06 (0.000) |
| | 20d-s2-broken | 111 / 53 | 55% | +0.09 | +0.14 / +0.04 | −0.06 (0.000) |

By side, across 10 large caps on the 20-session levels: shorts at the high +0.29R (57
trades), longs at the low −0.09R (54 trades). Oct–Dec 2026 was a falling market, so
"fade the high" was helped by the tape. On the 52-week levels, 10 of the 17 trades are
AAPL shorts at its all-time high.

## 6. What this does and doesn't show

- **It's a small sample.** The month gives 10 trades on 9 days, and the 52-week edge
  is rare (17 trades in 10 stocks × 60 days). This is below the repo's bar (≥ 30
  distinct days) for calling anything an edge.
- **The timing is real.** Every run beats a random entry on the same day, same side,
  same stop and same trail (p ≤ 0.015, except the tiny SNDK/NVDA holdout). Fading at
  the level is much better than fading at a random time on the same day.
- **The trail mostly holds to the close.** Most winners end at the 15:55 close, not on
  a trail stop. The broken-support trail is the one that books pullbacks like Thursday's.
- **2% beats 1%.** 1% beyond the zone is inside the noise on these names. Same lesson as
  the reversal family (LEARNINGS 2026-11-10, H18).
- **One rule was fixed after the first run, and it's disclosed.** As pre-registered, an
  open anywhere short of the stop counted as "inside". That filled gaps that had
  already gone through the level, with the stop cents away (NVDA 11-20: −2R from cost
  alone). The fix is "the open must be inside the zone". With the original rule, the
  month was −0.31 to +0.18R (`--open-rule stop`). The out-of-sample runs used the fixed rule.
- **Not modelled:** news, the market's direction, volume, 1-minute fills, the inverse
  ETF's cost and decay (R carries over to a 2x ETF, the $ cost doesn't).

## 7. Next steps

1. **Collect, don't trade it yet.** Track it as H20 (LEARNINGS): re-run the screen on
   new sessions only (after 2026-12-18), on ANT, SNDK, NVDA and the 10 large caps,
   with these rules unchanged. The variant to watch is **52w, 2% stop, broken-support
   trail**.
2. **Keep / kill:** keep if avg net R > 0 at ≥ 30 new distinct days, still > 0 without
   the best day, beating the random-entry null at p < 0.05. Kill if ≤ 0 there. Check the
   long and short sides separately, since the shorts were helped by a falling market.
3. **If kept:** turn it into a setup module (`stockanalyzer/setups/level_fade.py`) per
   `setup-lab`. That is an `[ALGO]` PR: adding a setup changes the algorithm. The trail
   needs its own exit path, because the harness's judge is a fixed stop/target.
4. **Live use meanwhile:** the live watcher can show it as a WATCH line ("ANT 1.4%
   under 52w high + $135"), with no bot entries.

## 8. Built: the setup and its live bots

The user's call was to run it live under test rather than collect on the screen only.

- **Setup**: `stockanalyzer/setups/level_fade.py`, with the rules of §2. One variant,
  `lvl-52w-s2` (2% stop), a paper bot in `setup_bots.LIVE_VARIANTS`. The 1% stop
  (`lvl-52w-s1`) was dropped after the gate: −0.79 R on 4 NVDA days in its replay A/B.
- **Short side**: the book is long-only, so the fade of a 52-week high is a long in the
  stock's inverse ETF, with the levels read on the stock. The link comes from the
  user's ETF links. **ANTZ needs a user link** (ANTZ → ANT, −2): its fund name, "Tradr
  2X Short Anthropic", names no ticker. SNDQ → SNDK and NVD → NVDA are auto-detected.
  On a plain stock (ANT, NVDA, SNDK) only the bounce at the 52-week low trades.
- **Opening range**: this setup may fire before 09:45 (`OPENING_RANGE_OK`); the other
  setups keep the freeze.
- **Exit**: rows open `managed`; the book runs `level_fade.trail_stop` on each radar
  cycle (breakeven at +1R, then 0.3% under each broken 5-min swing high); flat at
  the close.
- **Harness** (last 21 sessions, the stocks and their 2x ETFs): `lvl-52w-s2` 15 trades /
  9 days, +0.17 R, null p 0.010 (the 1% stop: −0.21 R). Thursday on ANTZ +0.70 R.

