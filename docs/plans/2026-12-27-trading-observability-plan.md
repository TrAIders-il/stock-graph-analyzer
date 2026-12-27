# Plan: range reports and full trading observability

Date: 2026-12-27 · Status: **approved; see section 10 for what was built and how it differs** · Builds on #66 (daily report, merged)
and #67 (long-term portfolio bots in the report, open)

## 1. The goal

Pick any day, week or date range and see exactly what happened: which bots traded, which
tickers, every trade, each day's profit or loss, and the total. Then slice it by bot,
strategy, ticker, hour or market condition, and be able to tell *why*: why a trade was
taken, why it ended as it did, and why a bot did not trade.

Questions the finished feature must answer:

1. How much did I make or lose, per day and over the range, in $ and in % of the account?
2. Which bot, strategy, ticker or hour made it, and which lost it?
3. Is a result real, or five lucky trades?
4. Did a trade lose because of a bad entry, a bad exit, or the market that day?
5. Why did a bot not trade: no signal, blocked by a rule, switched off, or was the system down?
6. What did a code change do to a bot's results?

## 2. What we have today

| Data | State |
|---|---|
| Every trade: entry, stop, target, exit, times, fee, P&L, reason closed | Complete (`trades`) |
| Why it was opened | Rich for `bot-GO` / `bot-70` (checks, signals, indicators, ~20 KB each); thin for day-trade bots (a sentence and R:R) |
| Stop moves | Kept for managed bots only (`trade_events`) |
| Closing prices of positions held overnight | Kept since #66 (`daily_reports`) |
| When a bot was switched on or off | Complete (`bot_switch_events`) |
| Long-term portfolio bots | Daily value and every sale, in their own accounts (#64) |

### What is missing

| # | Gap | Evidence | What we can't answer |
|---|---|---|---|
| G1 | **A decision not to trade is thrown away.** Every rule already returns a reason in words, and it is dropped when it says no | `radar_worker.py`: `if not decision.fired: continue`; `virtualbook.open_position` returns `None` when the fee is not worth it | 5 |
| G2 | **Best / worst price during a trade** is kept for managed bots only; for the others it is stored as 0, which looks like a real zero | `mfe_pct` / `mae_pct` are written only in `manage()` | 4 |
| G3 | **What happened after the exit** is not recorded | no field | 4 |
| G4 | **A stop is booked at the stop price even when the price was already below it**, so losses can look smaller than they would be | `mark()` calls `_finish(row, row.stop, "stop_hit")` | 1, 4 |
| G5 | **Market condition** (QQQ, sector, gap, volume) is not stored the same way for every bot | snapshots differ per bot | 2, 4 |
| G6 | **Uptime is not kept.** Only the latest heartbeat exists, so "0 trades" and "the worker was down" look the same | `worker_status` has one row | 5 |
| G7 | **The app version is not stored on a trade** | no field in `trades` | 6 |

## 3. Do the daily reports need separate storage?

**They are already saved** (one row per day in `daily_reports`), and nothing more is needed
for speed. Measured on an invented book of 20,000 trades with 21 KB of decision data each,
on SQLite on the development PC (not on the NUC's PostgreSQL):

| Range | Trades | Read | Calculate |
|---|---|---|---|
| 1 day | 74 | 0.06 s | under 0.01 s |
| 7 days | 368 | 0.07 s | 0.02 s |
| 30 days | 1,661 | 0.15 s | 0.07 s |
| 90 days | 4,997 | 0.35 s | 0.20 s |
| 1 year | 20,000 | 1.3 s | 0.9 s |

One index on `(user_id, closed_ts)` cut the 7-day read from 72 to 29 ms.

**Decision:** one source of truth per fact, no second copy of trades.

- Trades and their results are always read live from `trades`.
- `daily_reports` supplies what can't be recalculated: the closing prices of held positions.
- Finished days don't change, so the page caches them. No summary table until a real range
  is measured above 2 seconds on the NUC.

## 4. How the numbers work

These rules keep every screen consistent.

- **Day result** = what the day itself added. A position held overnight counts from the
  previous close (as in #66).
- **Range result** = the sum of its day results. It must equal realized P&L in the range plus
  the change in open P&L. An automatic test and an on-page check enforce this.
- **%** = out of $10,000 per bot ($100,000 for a portfolio bot), never compounded. The range
  total is out of the bots *active in the range*, a fixed number for all its days, so
  daily percentages add up.
- **Trades versus ideas:** several bots can take the same plan. Money is counted per trade;
  the quality of a strategy is judged per idea (`cohort_id`), as `CLAUDE.md` requires.
- **Sample size is always shown.** Win rate comes with its likely range. Below 30 distinct
  trading days a line is marked "too early to judge", and no screen ranks it as best or worst.
- **Unknown is never shown as zero.** Missing data gets its own mark and a count.

## 5. The screens

One **Reports** page. A bar at the top controls everything below it:

```
[ Today | Yesterday | This week | Last week | Last 5 | Last 30 | Month | From..To ]
[ Bots v ] [ Strategy v ] [ Ticker v ] [ Kind v ] [ Won / Lost ]   compare: [previous period]

 Result      Win rate       Avg per trade   Worst fall    Fees     Trades / ideas
 +1.8%       54% (41-66)    +0.12 R         -0.9%         $210     42 / 31

 [ daily bars: green / red ]           [ running total ]

 Day      Result    %      Trades  Won  Best bot     Worst bot    Notes
 Mon 21   +$62     +0.3%   9       5    bot-gap-mgd  xfade-chop
 Tue 22   -$38     -0.2%   6       2    ...          ...          worker down 40 min
```

| Tab | What it answers |
|---|---|
| **Overview** | Total, each day, running total, change against the previous period. Click a day to open its daily report |
| **Bots** | One line per bot: result, %, win rate, average R, profit per $1 lost, worst fall, fees, longest losing run. Click for the bot's own page |
| **Tickers** | The same per ticker, and a bot x ticker grid coloured by result |
| **Explore** | Build your own table: choose rows (bot, strategy, ticker, weekday, entry hour, score band, reason closed, market condition, app version), columns and a measure |
| **Trades** | Every trade, filterable and sortable. Click for the chart with entry, stop moves and exit, the reason for entry, best / worst price, and what happened after the exit |
| **Not traded** | Per bot and ticker: how close it came, which rule stopped it, how often |
| **Health** | Hours the worker ran, gaps, failed scans, missing prices, bots switched off |

Every table has a CSV download. A filter set can be saved by name ("my gap bots, this month").

## 6. New data, kept small

| Table / column | Holds | Size | Written by |
|---|---|---|---|
| `trade_outcomes` (one row per closed trade) | Best and worst price in R and when; price 30 min, 60 min and at the close after the exit; share of the best move that was kept; realistic stop fill; QQQ and sector move that day and up to entry; gap; relative volume | ~1 row per trade | The report thread, after the close, from 5-minute bars. **Never touches trading code.** Closes G2-G5 |
| `bot_decisions` (one row per user, day, ticker, bot) | Furthest stage reached, last reason, count per rule that blocked it, first / last time | At 30 tickers x 14 bots: 420 rows a day, ~106,000 a year | The worker. Closes G1 |
| `worker_sessions` (one row per day) | Scans done and failed, minutes covered, longest gap, version | 1 row a day | The worker. Closes G6 |
| `trades.release` | The version that opened the trade | 1 column | `open_position`. Closes G7 |

Why `bot_decisions` is a daily summary: the worker scans about every 30 seconds, so writing
every "no" would be around 300,000 rows a day at that size.

Limits to know in advance:

- **5-minute bars are approximate.** Within the entry and exit bars the order of the high
  and low is unknown, so those are marked. Yahoo serves only the last 60 days of them; older
  trades are filled from the private bar archive where it covers the ticker, else left unknown.
- **Decisions, uptime and version cannot be rebuilt for the past.** They start the day they
  ship. That is the reason to ship stage 2 early.
- **Closing prices** of old held positions can be filled back from Yahoo daily bars.

## 7. Build order

Each stage is its own PR and useful alone.

| Stage | Contents | Risk to trading |
|---|---|---|
| **1. Range reports** | Date range and filters, Overview, Bots, Tickers, Trades list, comparison, CSV, the index, back-fill of old daily closes, sum check | None: reads only |
| **2. Start collecting** `[ALGO]` | `bot_decisions`, `worker_sessions`, `trades.release` | No decision changes, but it edits protected worker functions, so it needs `algo-gate`, a before / after replay and your explicit approval |
| **3. Trade quality** | `trade_outcomes`, trade page with chart, back-fill of 60 days | None: runs after the close |
| **4. Explore** | The build-your-own table, grids, saved views, bot page, before / after a version | None |
| **5. Not traded and Health** | The two screens over stage 2's data | None |
| **6. Automatic summaries** | Weekly and monthly report saved like the daily one, and a short list of things that need attention (a bot's losing run beyond its normal, a day with no scans, missing prices) | None |

Stage 1 answers the request as asked. Stage 2 goes second because its data only
accumulates from the day it ships.

### Done means

- **Stage 1:** the sum of days equals the range total to the cent on the real book; 30 days
  opens in under 1 second on the NUC; every number on Overview can be clicked down to its trades.
- **Stage 2:** `algo-gate` and the replay show identical trades before and after; a failed
  write never stops a scan; a full day adds under 1% to scan time.
- **Stage 3:** best / worst price agrees with the managed bots' own live values within one
  5-minute bar's range; unknowns are counted, never zero.
- **Stages 4-6:** Explore totals equal Overview for the same filters; weekly equals the sum of its days.

## 8. Deliberately left out

- **External tools (Grafana, Metabase):** another service to run and secure on the NUC, and
  they don't know ideas, R or the account rules. PostgreSQL stays open to them later.
- **Changing how stops are filled in the book (G4):** that changes results, so it would be a
  separate `[ALGO]` decision. The report shows booked and realistic side by side first.
- **Automatic tuning or switching off of bots from the report.** It shows evidence; a change
  goes through `algolab/LEARNINGS.md`.

## 9. Defaults chosen

| Choice | Default |
|---|---|
| Account per bot | $10,000, fixed |
| Week | Monday to Friday, New York days |
| Retired bots | Hidden, with a switch; always included in past totals |
| Portfolio bots | Shown beside the others, never added into the $10,000 totals |
| "Too early to judge" | Fewer than 30 distinct trading days |
| Keeping data | Forever; revisit if the database passes 5 GB |

## 10. As built

Three PRs instead of six, so that the only one that touches trading code is small:

| PR | Stages | Trading code |
|---|---|---|
| A: range reports, Explore, week / month tables, attention list, saved views | 1, 4, 6 | Not touched |
| B: trade quality, and the Not traded and Health screens | 3, 5 | Not touched |
| C `[ALGO]`: the worker hooks that collect reasons, uptime and version | 2 | Hooks only |

Differences from the proposal:

- **Weekly and monthly summaries are not stored.** The page works them out from the same days,
  so they can never disagree with the daily numbers, and they are always up to date.
- **Older days fill themselves in.** The report thread writes about 20 missing past days per
  look, back to the first trade, so the running numbers of old overnight positions are known.
  Prices are taken as they traded that day (splits undone).
- **From a trade to the simulator.** A trade's page opens Replay on the same ticker and day,
  with the same bot switched on, three bars before the entry, and draws the real entry and
  exit when the tape reaches them. Only the last 60 days, like the rest of Replay.
- **The trades come first.** Overview and One day open with the closed trades' net profit, in $
  and out of the money put into them, and one shared list of trades (`ui/trade_list.py`). A
  click on any cell opens the trade in a pop-up with its chart and the way to the simulator.
- **Slow downloads wait for the close.** Past closing prices and trade quality are fetched only
  outside regular hours, so they never compete with the live prices the bots read.
