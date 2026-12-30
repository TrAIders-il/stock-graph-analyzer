# Pinned execution functions changed on review/gate-math-64ef514

`tests/test_bot_execution_restore.py` pins the functions that decide when and how bots trade. Seven
checks fail on this branch because the behavior changed on purpose. **The pins are unchanged.** They
should be updated only in the `[ALGO]` pull request, after a review of each row below.

| Pinned check | Before (`64ef514`) | Now | Why it is needed |
|---|---|---|---|
| `app.py:_quiet_price` | Any last price, or the last bar's close when there was no quote | Only a fresh quote (`setup_bots.current_price`: under 60 s old, 300 s for one built from bars), else none | A position could be closed at an old price that no longer traded |
| `app.py:_radar_body` | Bots entered, then exits were managed, then stops and targets were marked | Stops and targets are marked, then exits are managed, then bots enter. No fresh price: none of it runs | A stop tightened on a print could fill on that same print, and a new entry could be stopped by the print that opened it |
| `app.py:_run_bots` | Entries blocked only in the first 15 minutes; an immediate swing order filled at the plan's price | Also blocked before the open and after the close; it fills at the current price | The plan's price may never have traded after the signal. Outside the session there is nothing to fill against |
| `app.py:_run_reversal_bots` | Higher trend read from 1M, then **5D**, then 6M. Entries blocked only in the first 15 minutes | 1M, then 6M, then 1Y. Also blocked before the open and after the close | 5D is an intraday chart, not a higher trend. The worker (`run_reversal_bots`) and the replay (`asof.higher_trend`) made the same change; leaving the app on 5D would make it decide differently on the same stock. The worker never enters outside the session; a fresh pre-market quote let the app do it |
| `radar_worker.py:run_forever` | One loop | Also starts the `protect_positions` thread, which writes its own heartbeat. The container is unhealthy when either one stops | A held stock whose analysis failed had no stop or target check until it recovered, and nobody would have noticed if the thread had died |
| `radar_worker.py:process_analysis` | One transaction: notice, entries, then manage and mark | Protective mark and manage are committed first, on their own. Entries then need a fresh price in the regular session | A failed entry or notice rolled back a stop that had already been hit |
| `app.py:_portfolio_panel`, "Close at market" | Without a quote it closed at the entry price | The position stays open, with a warning | It booked a flat result that never happened |

Effect on bots: fewer entries (no stale prices, none outside the session), other fill prices for the
swing bots, different exits when a stop moves, and a different reversal filter in the app when a stock
has no 1M report. Entry scores, thresholds and setup rules in these functions did not change.

## Changed again on 2026-12-30

The same seven checks fail. The pins are still unchanged. Review these with the table above:

| Function | Added since | Why |
|---|---|---|
| `app.py:_radar_body`, `_run_bots`, `_run_reversal_bots` | They act on `fresh_price`, a price that carries its own time, and hand that time to the book (`quote_ts`). The price on the screen is display only | A display price could be older than the one that already moved a stop |
| `radar_worker.py:process_analysis`, `run_forever` | The clock is read at each decision, per ticker, instead of once per cycle. Fund links are looked up before the cycle | With many tickers the last decision used a time minutes old |

The book skips a price older than the last one a position was marked with (`trades.last_mark_ts`).

The accounting work of 2026-12-29 did not touch these functions: their fingerprints are the same
before and after it. In `_portfolio_panel` it changed only what is displayed; the calls that trade
are the same.
