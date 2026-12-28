# Long-term portfolio bots

Three $10,000 paper accounts that trade whole stock indexes on finished daily bars.
They are separate from the virtual book: no user radar, no $1,000 stakes, no intraday
marks, and nothing in `virtualbook`, the swing plan or the setups changes.

| Bot | Universe | Rule |
|---|---|---|
| **Rebound Select 50** | S&P 500 | A stock that opens 2%+ over its prior close, closes above its open and is still under its 200-day average, with all three grade points: 20%+ under the 200-day average, volume at most its prior 20-day average, SPY up less than 7.85% in 20 days. Bought at the next open; the free cash is split over that day's picks, at most 50% of the account and $2,000 each. Stop 2 ATR under the entry, trailing stop 3 ATR under the highest close, sold at the close after 20 days. |
| **Momentum 10** | S&P 500 | The 10 stocks with the biggest 189-day (9-month) gain, re-picked at each month's last close and traded at the next open. Stayers are kept, leavers sold, their cash split over the newcomers. |
| **Momentum 3 Markets** | S&P 500, S&P 400, Tel Aviv (125 largest) | Momentum 10 in each market, a third of the account each, reset to thirds at each part's re-pick. The Tel Aviv third was changed into shekels once at the start rate (`fx0`) and is counted at that rate, so there is no daily currency effect. |

Costs: $2.50 on every order (a buy, a sale, a top-up or a trim, in every market), the same
`costs.ORDER_FEE` as the rest of the app. The bundled history from before the accounts were
added here paid $0.02 a share on US sales instead and is kept as it was. Fees may take at most 2%
of an order, so a new position is at least $250 (it pays to buy and to sell) and a top-up or
a trim at least $125; anything smaller is not made and the cash waits. Dividends are paid in cash on the ex-day.
No buy or top-up takes what was paid for one stock over $2,000 (`costs.MAX_ENTRY_USD`); the
cash that leaves over waits.

The accounts started outside the app with $100,000. The worker's first run after 2026-12-27
scales each one to $10,000 (`rules.resize`): shares and dollar amounts, history included, are
divided by 10, so every return stays the same. Old positions can therefore show as more than
$2,000; they are kept until their own rule sells them.

The stock lists are frozen as they were when the accounts started
(`stockanalyzer/portfoliobots/universe/*.csv`).

## Where things are

| Path | What |
|---|---|
| `stockanalyzer/portfoliobots/rules.py` | The trading rules: pure functions on a plain-dict account |
| `stockanalyzer/portfoliobots/engine.py` | Prices (Yahoo daily bars, 2 years), finished days per market, splits, catch-up |
| `stockanalyzer/portfoliobots/__init__.py` | `run_once`, `due`, `accounts`, `import_state` |
| `stockanalyzer/portfoliobots/seed/*.json` | Each account's history when it was added; the first run starts from it |
| `stockanalyzer/db/repositories/portfolio_bots.py` | `portfolio_bots` table: one row per bot, the whole account as JSON |
| `stockanalyzer/ui/portfolio.py` | The section under **Long term** on the Info page |

The accounts are shared by every user (market-wide, like a benchmark), so the table
has no `user_id`. Only the worker writes it; the page only reads it.

## Running

The `portfolio-bots` Compose service runs `python -m stockanalyzer.portfoliobots loop`.
Every 30 minutes it checks whether a close has finished since the last update
(16:20 New York for the US, 18:00 Israel for Tel Aviv). If so, it downloads the
daily bars (about 1,030 tickers, about a minute) and replays every finished day
since each account's last day. A run that finds no new day (the data is not out
yet, or it was a holiday) is retried after 2 hours. A bot holding a stock that has
no prices is left as it was and the problem is logged, rather than guessed.

```sh
docker compose logs portfolio-bots                                   # what it did
docker compose exec portfolio-bots python -m stockanalyzer.portfoliobots status
docker compose exec portfolio-bots python -m stockanalyzer.portfoliobots run   # once, now
```

Locally (after `alembic upgrade head` on the same `DATABASE_URL`):

```sh
DATABASE_URL=sqlite:///.local/dev.db .venv/Scripts/python.exe -m stockanalyzer.portfoliobots run
```

To replace an account with a fresher export of its history:
`python -m stockanalyzer.portfoliobots import <bot> <state.json>`.

## How we know the rules are the same

The accounts ran outside the app from October / November 2026. On the same daily
prices, and with the cost the accounts had then ($0.02 a share on US sales), this code and
the original paper-account code produce identical accounts,
to the cent, for all three bots from 2026-11-20 to 2026-12-21 (every trade, every
holding, every daily equity value, including the 30 November re-pick).
That was before the $2.50 fee, the order minimums and the $2,000 cap, which make them differ since.
`tests/test_portfoliobots.py` covers the rules, catch-up, splits, storage, the
bundled histories and the page helpers.
