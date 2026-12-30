# What the fixes did to the replayed results

**More than half of the profit in the old replay was costs it had not paid.** On the same bars, `64ef514`
reported about +$1,386 for 130 paper trades. After the fee, the spread and slippage the same trades
earned +$642. With fills that could really have happened, this branch earns +$425 on 113 trades.

These sessions were already known when the rules were written. The numbers explain the difference
between two versions of the code. They are not evidence that any bot makes money.

## B and C, separately

| Step | Dollars | Trades |
|---|---:|---:|
| As `64ef514` reported it (its own R times each trade's risk) | +1,386 | 130 |
| **C · costs:** fees | −650 | |
| **C · costs:** spread, slippage and rounding | −94 | |
| Same trades, all costs paid once | +642 | 130 |
| **B · time and fills:** same bot, stock and day, other fill or size | −275 | 110 |
| **B · time and fills:** trades no longer taken | +16 | 20 fewer |
| **B · time and fills:** new trades | +43 | 3 more |
| This branch | +425 | 113 |

- **C is certain, B is not.** Costs apply to every trade. The B total of −$217 depends on one day: without
  2026-11-05 it is about +$132.
- **That day shows the fault.** The double bottom on SNXX was bought at $27.60, on the bar that
  confirmed its second low, and made +$102. The confirmation was known at 11:15, when the price
  was already $29.12. The next possible fill was $29.52, and the trade lost $123.
- **Several bots take the same idea** (`xfade-dbl-bottom`, `xfade-score`, `xfade-chop`), so 130 trades
  are far fewer than 130 separate ideas. The trades fall on 33 dates.

## By bot

Net dollars with the same costs on both sides, so this table shows B only.

| Bot | `64ef514` | This branch | Trades | Note |
|---|---:|---:|---|---|
| `bot-gap-mgd` | +170 | +165 | 12 → 12 | Same trades, one bar later |
| `bot-gap-score` | +401 | +373 | 11 → 12 | Four trades now use the $2,000 size: the replay reads the sector of the stock behind the fund, as the live bot does |
| `xfade-dbl-bottom` | +87 | −138 | 27 → 24 | 2026-11-05 alone is −$225 |
| `xfade-early-1r` | +116 | +111 | 20 → 21 | |
| `xfade-score` | +210 | +105 | 23 → 17 | |
| `xfade-chop` | −108 | −93 | 10 → 8 | |
| `rev-strong-touch` | −100 | −49 | 10 → 5 | No winner on either side |
| `rev-strong-vol` | −21 | 0 | 1 → 0 | |
| `rev-trend-confirm` | −34 | −34 | 3 → 3 | |
| `rev-trend-vol` | +24 | +23 | 1 → 1 | |
| `sb-am-bias` | −58 | −3 | 6 → 3 | |
| `sb-mkt` | −23 | +14 | 1 → 2 | |
| `gfr-2r` (trades nowhere) | −22 | −50 | 5 → 5 | |

The gate marks every bot here `insufficient`: too few dates to judge. In December it asks for a review of
`gfr-2r`, `rev-trend-confirm`, `rev-trend-vol`, `bot-gap-mgd` and `xfade-chop`, whose R or win rate fell.

## How it was run

`scripts/algo_replay_ab.py --base 64ef514 --all-days` on bars fetched 2026-12-27, $1,000 a trade
(scored bots $1,000 or $2,000), both sides after the rule against two funds on one stock.

| Tickers | Sessions | Result |
|---|---|---|
| SNXX, SNDQ | 2026-11-30 to 12-23 | Complete. The replay and the harness agree on the new code |
| SNXX, SNDQ | 2026-10-27 to 11-25 | Marked invalid because of `64ef514`: its replay and harness disagree about one trade on 2026-11-05. The new code agrees with itself |
| NBIZ | 2026-11-10 to 11-25 | Marked invalid because of `64ef514`: on 2026-11-17 it bought at 15:55, in the last bar, and had no bar left to sell in. The new code refuses that entry. The day is left out of both sides |

**Left out:** 2026-11-27 and 12-24, half days whose last bars are missing in the data. The new check
refuses such days instead of replaying them. NBIZ ran on one complete stretch only, because several of its
other days miss single bars.
Swing bots and portfolio bots are not in this comparison.
