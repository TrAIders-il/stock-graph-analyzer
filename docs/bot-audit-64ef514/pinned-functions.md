# Pinned execution functions changed on review/gate-math-64ef514

`tests/test_bot_execution_restore.py` pins the functions that decide when and how bots trade. Seven
checks failed on this branch because the behavior changed on purpose.

## Review record, 2026-12-31: all seven accepted

Reviewer: Astra, from the code and 187 focused tests (passed, 2 skipped). Reviewed files, as git blobs:
`app.py` `87400dc`, `stockanalyzer/radar_worker.py` `fe1dd1e`. These are safety changes to paper
trading. They prove nothing about real fills.

| Pinned check | Accepted behavior | Pin |
|---|---|---|
| `_quiet_price` | Only a fresh quote, else no price | `repin.py` |
| `_radar_body` | Mark, then manage, then enter | `repin.py` |
| `_run_bots` | Enters only with `phase == "regular"` and a price | `repin.py` |
| `_run_reversal_bots` | Enters only with `phase == "regular"`; higher trend from 1M, 6M, 1Y, as the worker | `repin.py` |
| `run_forever` | Waits for the protection thread before it gives up the lease | `repin.py` |
| `process_analysis` | Commits protection before entries; `protection_pass` covers stocks taken off the radar | `repin.py` |
| `_portfolio_panel` calls | Cancels an armed order explicitly, refuses to close shares without a price | Updated by hand in `_PORTFOLIO_WRITES` |

**The six fingerprints are not written yet.** They need Python, which the session that prepared this
could not run. Until the command below has run, those six checks stay red:

```
python docs/bot-audit-64ef514/repin.py --write
```

It pins the two blobs above and nothing else, and first runs the behavior tests of the table further
down. If either file changes, it stops: review the change, don't edit the blob id to get past it.

The rest of this page is the history that led to the review.

## What changed since `64ef514`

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

Added to the table above:

| Function | Added since | Why |
|---|---|---|
| `app.py:_radar_body`, `_run_bots`, `_run_reversal_bots` | They act on `fresh_price`, a price that carries its own time, and hand that time to the book (`quote_ts`). The price on the screen is display only | A display price could be older than the one that already moved a stop |
| `radar_worker.py:process_analysis`, `run_forever` | The clock is read at each decision, per ticker, instead of once per cycle. Fund links are looked up before the cycle | With many tickers the last decision used a time minutes old |

The book skips a price older than the last one a position was marked with (`trades.last_mark_ts`).

## Changed again on 2026-12-31, and a recommendation per pin

"Accept" depends on the tests in the last column. Astra reported the focused tests as passed, and
`repin.py --write` runs these files again before it writes. The PostgreSQL one still has to run in CI.

| Pinned check | Changed today | Recommendation | Tests that decide it |
|---|---|---|---|
| `_quiet_price` | No | Accept | `test_app_execution.py`: `test_the_portfolio_reads_only_a_fresh_quote`, `..._has_no_price_when_the_analysis_failed` |
| `_radar_body` | No | Accept | `test_a_print_is_marked_then_managed_then_may_enter[app]`, `test_book_concurrency.py`: `test_app_and_worker_act_once_on_the_same_print` |
| `_run_bots` | A missing price or phase opened at the plan's price. Now only `phase == "regular"` with a price enters | Reject `92a3fb8`, accept this version | `test_no_swing_or_gap_bot_enters_without_a_price_and_the_session`, `test_a_swing_bot_fills_at_the_current_price_not_at_the_plans` |
| `_run_reversal_bots` | A missing phase could enter. Now only `"regular"` | Reject `92a3fb8`, accept this version | `test_reversal_bots_need_the_session`, `test_app_worker_and_replay_read_the_same_higher_trend` |
| `run_forever` | The protection thread was not waited for: the lease was free while it could still mark. Now it is joined first (`position_protection`) | Reject `92a3fb8`, accept this version | `test_radar_worker.py`: `test_the_lease_is_given_up_only_after_the_protection_pass_ended`; on PostgreSQL `test_postgres_the_next_worker_waits_for_the_protection_pass` |
| `process_analysis` | No | Accept | `test_a_print_is_marked_then_managed_then_may_enter[worker]`, `test_exit_protection.py`: `test_a_held_position_outlives_its_place_on_the_radar`, and the existing rollback test |
| `_portfolio_panel` calls | An armed order is cancelled by `virtualbook.cancel_order`, which never sells. `close_position` is called only with a price | Reject `92a3fb8`, accept this version | `test_the_close_button`, `test_only_an_armed_order_can_be_cancelled_and_only_a_price_sells` |

The live callers always passed a price and a phase, so the first two rejections were open doors and
not trades that happened. `_run_setup_bots` is not pinned; it got the same rule.

## The accounting work

The accounting work of 2026-12-29 did not touch these functions: their fingerprints are the same
before and after it. In `_portfolio_panel` it changed only what is displayed; the calls that trade
are the same.
