---
name: bar-archive
description: Fetch years of 5-minute stock bars from Twelve Data (free plan) and keep them in the archive database for backtests, without ever requesting a saved range again. Use for "fetch / store history for SNDK", "add NVDA to the archive", "what do we have saved", "run the daily archive", a scheduled prompt that extends the coverage each day, or when a backtest needs more than Yahoo's 60 days.
---

# bar-archive — long 5-minute history, stored once

Regular-session 5-minute bars, from 2020 (or the listing) to the last finished session,
in the tables `archived_bars` and `bar_archive_state`. Research data only: the app, the
radar worker and the bots never read it.

## Why we collect

Yahoo serves 5-minute bars for the last 60 days only, so every setup backtest is judged
on one market regime and a handful of trades per setup. That is too few to tell an edge
from luck (see the guardrails in `algolab/LEARNINGS.md`). The archive goes back to 2020:

- **More trades per setup**, so win rate and net R mean something.
- **Several regimes** (2020 crash, 2022 bear market, 2023-2026 rally), so a setup that
  only works in one of them shows up.
- **Honest validation**: tune on some years, test once on years never looked at.
- **Repeatable results**: the bars stay put, so two runs months apart compare code, not data.

Goal: every ticker in `tickers.txt` complete, then one finished session added per day.
Collect the tickers we trade or use as a reference, not the whole market.

Not connected yet: `setups/harness.py` and the replay still download their own bars. Until
that changes, read the archive as shown in "Reading it".

## First use

1. Put the two settings below in `.env`.
2. `init`, then `daily --new 3` (or `fetch` for named tickers), then `status`.
3. Schedule the daily run.

## Commands (repo root, project venv)

```bash
.venv/Scripts/python.exe -m scripts.archive_bars status              # coverage; no requests
.venv/Scripts/python.exe -m scripts.archive_bars fetch SNDK SOXL     # named tickers
.venv/Scripts/python.exe -m scripts.archive_bars daily --new 3       # the scheduled run
.venv/Scripts/python.exe -m scripts.archive_bars init                # once, on a new database
.venv/Scripts/python.exe -m scripts.archive_bars export DIR          # portable copy
.venv/Scripts/python.exe -m scripts.archive_bars import DIR          # load a copy
```

In a git worktree there is no `.venv`: use the main checkout's interpreter.

A saved ticker costs **0 requests**; a new finished session costs 1; a first backfill
costs about 4 per year of history (~30 back to 2020). Runs are paced to 8 requests a
minute, so one full backfill takes about 4 minutes: run `fetch` / `daily` in the
background. Stopping midway is safe, the next run continues from the last stored session.
Never start two runs at once: they share the allowance.

## Scheduled daily run

Do exactly this, unattended:

1. Run `daily --new 3`, after 16:30 New York time (earlier, it stores up to yesterday).
   It updates every archived ticker, then backfills the next three from `tickers.txt`.
2. Run `status`.
3. Report in a few lines: tickers updated, tickers added, requests used, how many are
   still to backfill, and any `failed` or `partial` line with its note.

Exit code 2 means a setting is missing: say which one and stop. On `failed`, report the
message; do not retry in a loop. `partial … provider has nothing yet` heals on the next
run. Do not edit code, commit or change settings in a scheduled run.

To cover another stock, add it to `tickers.txt` (order = priority). When the archive
shares the app's database, the radar's tickers are appended automatically.

## Settings (`.env`, git-ignored; never print or commit the values)

| Name | What |
|---|---|
| `TWELVEDATA_HISTORY_KEY` | Twelve Data key. **Not** `TWELVEDATA_KEY`: that switches the live app and bots to Twelve Data, an algorithm change. |
| `BAR_ARCHIVE_URL` | The archive's database: `postgresql://…`, or a local file such as `sqlite:///D:/StockArchive/bar_archive.db`. `DATABASE_URL` is never used instead. |

If one is missing, ask the user to add it to `.env` themselves; don't take it in chat.
`init` creates the tables in a database of its own. In an app database it refuses: there
the tables come with the deployed release (Alembic `20261222_01`).

## Moving to another database

For example from the local file to PostgreSQL, without downloading anything again:

1. `export D:/StockArchive/export` while `BAR_ARCHIVE_URL` is still the old database.
2. The user changes `BAR_ARCHIVE_URL` in `.env` to the new, empty database.
3. `init`, then `import D:/StockArchive/export`, then `status`.

The export is one gzipped CSV of raw bars per ticker (UTC times) plus `manifest.json` with
coverage and checksums. `import` checks the checksum, stores each ticker in one
transaction and reads it back. It skips tickers already saved as far, so it can be
repeated after an interruption. The daily run then continues from the same session.

## Reading it

```python
from scripts.archive_bars import open_engine, setting
from stockanalyzer import bar_archive
from stockanalyzer.db.session import bound_engine

with bound_engine(open_engine(setting("BAR_ARCHIVE_URL"))):
    bars = bar_archive.load("SNDK")     # Eastern index, open/high/low/close/volume
```

## Know the data

- **No pre-market or after-hours bars** (paid plans only). Setups that read the
  pre-market (Silver Bullet) see a different context than with Yahoo's bars.
- Prices are split-adjusted. When a stock splits, the next update notices that the last
  stored session was rescaled and replaces the ticker's whole history (~30 requests).
- Prices match Yahoo's 5-minute bars. **Volume is less reliable:** some recent
  bars carry the session's running total (1% of INTC and SNDK, 3% of SOXL, 11% of
  NVDA). `bar_archive.load` repairs most of them (`repaired_volume`: ~95%, NVDA 82%); the database keeps the raw value (`load(..., raw=True)`), so SQL
  on `archived_bars` sees the glitches. Treat volume-based results with extra care.
- Yahoo's own 5-minute volume is not split-adjusted, so the two differ by the split
  factor before a split (SNDK, 8:1 on 2026-11-20).
- `status` lists sessions the provider has no bars for (`missing`) or few (`thin`). An
  unscheduled market closure (e.g. 2025-01-09) shows as missing for every ticker.
- Personal use only under the free plan: do not redistribute the bars.
