# Does the replay trade like the running app?

A setup may only be tuned on the replay if the replay trades like the app. `scripts/live_parity.py`
answers that. It compares both sides trade by trade and lists every difference.

```
python scripts/live_parity.py load SNXX SNDQ NBIZ SOXL --hist .local/parity
python scripts/live_parity.py simulate SNXX SNDQ NBIZ SOXL --hist .local/parity --max-days 10
sh scripts/fetch_trades.sh                                   # the real trades, read-only
python scripts/live_parity.py compare exports/<time>/all.json --hist .local/parity --tree <checkout>
```

| Command | The live side is | It shows |
|---|---|---|
| `simulate` | The radar worker's own code, run through past sessions on a simulated clock. It gets the charts a download held at that second, from 1-minute bars, and keeps them as long as the app's cache does | Differences between the two programs |
| `compare` | The trades the running app really booked | The same, plus delays, outages and late prices. Use a checkout of the version that made the trades |

`load` adds to its folder and never replaces a bar (`scripts/parity_archive.py`). Yahoo keeps 1-minute
bars for 30 days, so run it at least every three weeks. Only finished days enter. A bar that comes back
with other values keeps its first ones, and both go to `conflicts.json`. **No window that ends on or after
such a bar can be evidence**, also when the bar is older than the window: the first session already reads a
year of daily and five years of weekly bars. Bars after the window hold nothing, because every chart is
cut at the moment of the decision. A split is refused, start another folder. `simulate --evidence` reads a
frozen copy in `snapshots/`, which later downloads leave alone.

A pair is **the same signal** when both bought in the same five-minute bar, the entry, stop and target
each differ by at most 0.10 R (R is the replay's planned risk), the money differs by at most 2%, and
both left for the same reason.
The report separately compares exit price and net dollars, even for matching signals.
Missing exits stay unresolved. When one bot has two trades on a ticker-day nobody can say which
matches which: that day is listed as not compared and the others go on. Minute coverage now counts every expected regular-session minute.

To let the gate use a run as evidence, name its window and a file:

```
python scripts/live_parity.py simulate SNXX SNDQ NBIZ SOXL --hist .local/parity --from <day> --to <day> --evidence parity.json
```

The file holds every session of the window and both sides' trades, matched or not. It counts only for
the code, packages and bars it was made with. Which bots it proves: [algo-gate.md](algo-gate.md).

**One missing minute holds the whole file**, and the message names it. If all five minutes of a bar are absent,
the worker walks an assumed path. If only some are absent, it builds the bar from those present and carries
the last observed price through a gap. Either case can hide a fill or change a stop. Could only the minutes from a trade's entry to its
exit be asked for? Not with this file: it lists booked trades, so it can't show that a gap elsewhere hid
no fill. Leaving thin sessions out is worse, because stops slip the most there. To narrow it, the file
would have to record every order either side considered, filled or not. A minute in which nobody
traded also counts as missing, because Yahoo's bars don't tell the two apart.

## What a replay may be used for

| Bots | Replay |
|---|---|
| `xfade-*`, `sb-*`, `gfr-*`, `lvl-*` | Finished-bar research. The sample supports signal agreement only for observed trades. `sb-*` made one trade, `gfr-*` and `lvl-*` none. Unobserved variants remain unverified |
| `rev-*` | **Not valid for single trades.** Live they react to a touch in the middle of a bar; the replay only sees how the bar ended. Use `simulate` |
| `bot-gap-mgd`, `bot-gap-score` | Same day and direction, entry up to one bar apart. Their volume is that of the unfinished bar |
| `bot-GO`, `bot-70` | Not compared yet: neither traded in the sample |

## Result on 2026-12-30

SNXX, SNDQ, NBIZ and SOXL, ten complete sessions of each (2026-12-04 to 12-23), the radar looking
once a minute, with real 1-minute bars. 40 ticker-days. **Measured with the earlier, wider tolerances**
(6.5 minutes, 0.25% of the price) and without an evidence file, so it promotes no bot. Run it again.

| Bots | Trades | The same | Other entry | Live only | Worker net $ | Replay net $ |
|---|---:|---:|---:|---:|---:|---:|
| Setups (`xfade-*`, `sb-am-bias`) | 29 | **29** | 0 | 0 | +175.18 | +182.95 |
| Gap bots | 4 | 0 | 4 | 0 | +111.34 | +115.36 |
| Reversal bots | 16 | **1** | 4 | 11 | **-101.04** | **+13.71** |

- **Setups:** 29 signals within the comparison tolerances: `xfade-dbl-bottom` 12, `xfade-score` 8,
  `xfade-early-1r` 7, `xfade-chop` 1, `sb-am-bias` 1. `xfade-score` and `xfade-chop` copy entries of
  `xfade-dbl-bottom`, so there are about 20 separate signals, not 29. The replay earns $8 more because
  it sells at the stop, while the worker looks every 30 seconds and sells at the price it then finds.
  Seven stops cost $11 more that way, one of them $7.
- **Gap bots:** the same two signals for both bots, bought one to two minutes earlier.
- **Reversal bots:** the replay misses most of their trades, and mostly the losing ones. Do not judge
  or tune them on a replay.

### Why the gap and reversal bots differ

The same 40 sessions with the unfinished bar hidden from the bots, the price kept current:

| Bots | The replay's signals also taken by the worker | Trades only the worker made |
|---|---:|---:|
| Gap bots | 4 of 4, on the same bar | 0 |
| Reversal bots | 4 of 5 | 4 |

So the unfinished bar explains the gap bots completely and the reversal bots in part. The rest is the
price: the replay asks whether the bar's **close** touched the support, the worker asks it of the
price one second later. On 2026-12-09 NBIZ closed a bar at 42.095 (no signal) and opened the next at
42.001 (signal). To be judged on a replay, a reversal bot must decide on the finished bar's close and
buy at the next price, as the setups do. That would change its live trades, so it is an `[ALGO]` decision.

Looking only once per finished bar is not enough: the gap bots then never buy, because the bar that
has just begun has almost no volume.

## What had to be equal, and now is

| Point | Before | Now |
|---|---|---|
| Charts in the replay | "2 days" and "5 days" were calendar days: on a Monday Friday was missing | Trading days, as Yahoo delivers them |
| | No year-to-date and 5-year chart; charts under 20 bars dropped | All seven charts, however short |
| | The 6-month and 1-year charts started too late for older sessions | Cut from two years of daily bars (`replay.daily_for_day`) |
| Charts in the live app | The 6-month and year-to-date charts are kept for 6 hours, 1 year for 12, 5 years for 24. Their "today" showed the price of the morning | Today's part is rebuilt from the 5-minute chart at every look (`asof.refreshed`) |
| Entry | The replay tried the next bar's open once. The live bot keeps trying for the whole bar | `setups.base.fill_in_bar`: the open, or else the highest price the cost rule accepts, if the bar came down to it |
| Bots compared | Research setups that nobody trades were included | Only the live list |

The charts the replay rebuilds were compared with real Yahoo downloads (SOXL, SNXX, SNDK, ANTC on
2026-12-29): the same bars in all seven, except one extra bar at the far end of the 6-month
and 1-year charts.

An entry inside a bar is booked carefully: the high of that bar may have come before the entry, so
only its close can prove a target. The optimistic case is reported beside it (`best_r`).

## What stays different

- **Inside a minute** nobody knows the path. `simulate` walks open, low, high, close.
- **Yahoo's delay** and downtime are not simulated. Only `compare` shows them.
- **1-minute bars** exist for 30 days. Older sessions use the assumed path for the whole bar.
