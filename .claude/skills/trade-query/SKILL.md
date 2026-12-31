---
name: trade-query
description: Answer free-text questions about the user's trades from the app database, as readable tables. Turns the question into a read-only query over bot trades, ideas, open positions and journal alerts. Use for "inspect strategy X in December", "best / worst trades of strategy X", "how did bot X do last week", "which setup makes money before 11:00", "compare X and Y", "why did X lose", "show trades on NVDA", or any request to look up, rank, filter, group or compare trade results. For a raw file dump of everything use trade-export instead; for algorithm post-mortems before code changes use algolab/analyze.py.
---

# trade-query — ask the trade book anything

Translate the question into one or more commands, run them, answer in tables.
Run from the repository root with `.venv/Scripts/python.exe` (`.venv/bin/python` on Linux).

```bash
PY=.venv/Scripts/python.exe
$PY -m scripts.trade_query catalog                                        # what exists: bots, setups, months
$PY -m scripts.trade_query inspect --strategy sb-mkt --period december    # full report
$PY -m scripts.trade_query sql "SELECT ... FROM closed_trades ..."        # anything else
$PY -m scripts.trade_query schema                                         # tables and columns
```

- `inspect` takes any mix of `--strategy`, `--period`, `--ticker`, `--top N`. Strategy is
  a bot or setup name; partial names work (`rev` = every reversal bot).
- Periods: `december`, `dec 2025`, `2026-12`, `2026-12-01..2026-12-15`, `today`,
  `yesterday`, `week`, `last-week`, `month`, `last-month`, `last-30d`, `all`. A bare month
  is its most recent occurrence. Periods filter on the **close** date, like the app.
- `sql` accepts one SELECT (`-` reads it from stdin), `--limit N` (0 = all rows),
  `--csv exports/name.csv` to save every row.
- Rows are copied from the database and cached for 10 minutes, so follow-ups are instant.
  Add `--refresh` when the user wants the latest. `--local` reads `.local/dev.db`.

## Choosing the command

| The user says | Do |
|---|---|
| "inspect strategy X in December" | `inspect --strategy X --period december` |
| "best trades made with X" | `sql`: `closed_trades`, `ORDER BY pnl_pct DESC`, show R too |
| "which strategy is best / works" | `sql` on `closed_trades` grouped by strategy, **and** `ideas` grouped by setup |
| "compare X and Y" | `sql` grouped by strategy over the same period |
| "why did X lose" | `inspect`, then losers' `mfe_pct` / `mae_pct`, `close_reason`, failed `checks` |
| a name you don't recognise | `catalog` first; if several could fit, name the one you used |

Pick sensible defaults and state them; ask only when readings would give different answers.

## Tables

SQLite syntax, over an in-memory copy. Run `schema` for the full column list.

- `closed_trades` — default choice. Closed, cancelled orders excluded (the app's report card).
- `ideas` — one row per idea. Several bots copy one plan, so use this to judge a *setup*.
- `open_trades` — open and armed positions. No live price, so no unrealized P&L.
- `trades` — everything, including cancelled orders.
- `journal` — radar alerts. Their `result_pct` is only filled after "Evaluate" is pressed
  in the app, so `status = 'open'` does not mean the alert is still running.
- `events`, `checks`, `signals` — per-trade detail, joined on `trade_id = trades.id`.

`strategy` is the bot; `setup` is the pattern. `r` is the result in units of initial risk
(like `pnl_*`, after the costs the trade was booked with), the fairest way to rank trades with
different stops. `gross_usd - fee_usd - drag_usd = pnl_usd`; `drag_usd` is the modeled spread and
slippage. `cost_basis` is `modeled` (both costs), `fee only` or `no costs`: older trades keep the
result they were booked with, so say so when a comparison mixes them (`docs/accounting.md`). `mfe_pct` / `mae_pct` are the best and
worst points reached. Times are New York time; `entry_time` is a 30-minute bucket.
Anything else saved with a trade: `json_extract(snapshot, '$.key')`.

```sql
-- best trades of a strategy
SELECT closed_at, ticker, setup, entry, exit_price, close_reason, pnl_pct, r, pnl_usd
FROM closed_trades WHERE strategy = 'sb-mkt' ORDER BY pnl_pct DESC LIMIT 10;
-- strategy ranking for a month
SELECT strategy, COUNT(*) AS trades, 100.0*AVG(win) AS win_rate, AVG(r) AS avg_r,
       SUM(r) AS total_r, SUM(pnl_usd) AS total_usd
FROM closed_trades WHERE close_month = '2026-12' GROUP BY strategy ORDER BY total_r DESC;
-- winners given back: reached +1R, still lost
SELECT closed_at, ticker, strategy, mfe_pct, risk_pct, pnl_pct, r
FROM closed_trades WHERE win = 0 AND mfe_pct >= risk_pct ORDER BY mfe_pct DESC;
```

Name output columns so they format themselves: `*_pct` → %, `*_usd` → $, `r` / `*_r` → R,
`win_rate` → % (multiply by 100).

## Answering

1. Lead with the answer in one or two sentences, with the numbers that support it.
2. Then the table(s) that answer it, trimmed to the useful columns and about 10 rows. Don't
   paste the whole `inspect` output. Put the rest in a CSV if the user wants it.
3. State what was counted: period, bots matched, trades and distinct ideas, data freshness.
4. No matches: say so and give the dates that do have data. Never fill gaps from memory.
5. Small samples: under 30 ideas describes what happened, not an edge. Don't recommend
   killing or re-weighting a setup from it (`algolab/LEARNINGS.md` guardrails).
6. Report results; don't tell the user what to buy or sell.

## Setup

Settings live in `.local/trade-export.env` (git-ignored, shared with trade-export). The
environment overrides it and `.env` is read last. Quote values with single quotes.

```sh
TRADES_DB_URL='postgresql://user:password@host:5432/stockanalyzer'   # connection string
TRADES_USER=admin              # app account; optional if there is only one
# or, with no TRADES_DB_URL, over SSH:
TRADES_SSH=user@host           # key-based login
TRADES_DIR=/path/to/repo/on/server
TRADES_COMPOSE='docker compose'
```

- "No database configured": ask the user to fill the file in themselves. Never ask for the
  connection string in chat, print it, or display the file.
- The server's PostgreSQL has no published port, so a connection string from this PC cannot
  reach it. Use the SSH settings there; don't suggest opening a port or tunnelling.
- Never swap in `--local` when the server is unreachable; say the server could not be read.

## Rules

- Read-only. The database only ever receives the fixed SELECTs in `SOURCES`; questions run on
  the copy. Never query the real database another way, and never add a write path.
- The cache (`.local/trade-query/`) and CSVs (`exports/`) hold private trades: never commit.
- When `trades` / `paper_trades` columns change, update `TABLES` and `shape_trade` in
  `scripts/trade_query.py`; `tests/test_trade_query.py` checks totals against the app's.
