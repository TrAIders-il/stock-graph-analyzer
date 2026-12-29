# Follow-ups for review/gate-math-64ef514

Not verified by the tests on this branch. None of it is part of the accounting change.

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
