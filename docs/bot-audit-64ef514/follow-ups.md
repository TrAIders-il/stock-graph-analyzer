# Follow-ups for review/gate-math-64ef514

Not verified or not finished on this branch. None of it is part of the accounting change.

## 1. Reversal entries before the open, in the app
`app.py:_run_reversal_bots` blocks only the opening range. `_run_bots` also blocks `premarket` and
`closed`, and the worker enters only in the regular session. A fresh pre-market quote may therefore let
the app open a reversal trade that the worker would refuse.
**Done when:** a test calls it with each phase and the app and the worker agree. Pinned, so `[ALGO]`.

## 2. The protection thread
`radar_worker.protect_positions` runs beside the radar loop. Not tested: both marking one position at
the same moment, a slow or failing provider, shutdown while it works, and what happens if it dies (the
heartbeat does not cover it). It marks stops and targets but does not manage trailing exits.
**Done when:** tests cover a stop hit while the radar has no plan, a provider error for one of two
stocks, and one close from two concurrent marks.

## 3. PostgreSQL locking
`TradeRepository.insert` locks the user's row before it reads the open positions. SQLite takes a
different path, and the local tests use only SQLite.
**Done when:** a test with `POSTGRES_TEST_URL` opens the same bot and stock from two connections and
exactly one row exists, with no deadlock against `mark` and `manage`. Run
`tests/test_postgres_integration.py` too: the reports now also read `drag_per_share` from the JSON
snapshot. The query was compiled for PostgreSQL here but not run on it.

## 4. Live quotes
`setup_bots.current_price` limits a quote's age, but a quote without a time is refused only when its
source is `derived` or `finnhub`. The limits (60 s and 300 s) have not been compared with real quotes.
**Done when:** a day of recorded quotes shows how often each source is refused, and a quote without a
time is always refused or the exception is written down.

## 5. One missing bar stops a portfolio bot
Found while reviewing the checkpoint. `portfoliobots/engine.py:_bar` refuses a day on which a held
stock has no bar, or no volume. The account then stays on the day before, and every later run stops at
the same bar unless the data provider fills it in. Reproduced with `momentum_10`: with one held stock missing one bar, or with zero volume
on one day, none of the four following sessions was processed. Before this branch the last price was
carried forward.
**Done when:** a day without a trade in one stock keeps its last price and blocks only orders in that
stock, and a test covers both cases. `[ALGO]`.

## 6. The exchange rate of an existing Momentum 3 Markets account
The Tel Aviv part used the fixed starting rate (`fx0`) and now uses the previous day's USD/ILS rate. An
account that already exists changes value on its first update for that reason alone.
**Done when:** that step is measured on a copy of the stored account and shown as a currency effect.

## 7. The broker router, before it is connected
Nothing calls the router yet, and it refuses when unsure. As it stands it would refuse every real order:
- It needs `quote_ts` in the trade's snapshot, and nothing writes it.
- With another position held it needs `user_id` on the trade, and book rows do not carry it.
- Its ledger (`brokers/ledger.py`) is a separate SQLite file under `.local/`. The project keeps its data
  in PostgreSQL through repositories, so it needs a table and a migration.
- IBKR can report the commission after the fill. The changed record is treated as a conflict and blocks
  new orders until someone reconciles it.
**Done when:** each point has a test against the simulated broker and the ledger is a repository.
