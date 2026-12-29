# Checkpoint status, 2026-12-29

**This is a checkpoint, not a release approval.** Nothing here has been pushed, deployed or
connected to a broker. It covers everything on `review/gate-math-64ef514` since `64ef514`: the
earlier execution and gate review, and the accounting work (`docs/accounting.md`).

The other documents in this folder describe the original commit `64ef514` and the first gate
candidate. `gate-math.patch` is that candidate. The code on this branch replaces it.

## What changed for the bots

Entry scores and the R:R thresholds did not change. These rules did, so trades will differ:

| Area | Before | Now |
|---|---|---|
| Setup and gap entries | At the signal's own price | First fresh quote after the signal bar; the next open in the replay |
| Stops | Always filled at the stop price | At the current price when it gapped through |
| Order of work | Entries, manage, mark | Mark, manage, entries |
| Day trades | Sold 2 minutes before the close | Sold 5 minutes before; no new ones after that |
| Swing expiry | 1.5 calendar days per planned day | Exchange sessions |
| Holidays | Any weekday was a trading day | Exchange calendar |
| Same underlying | Two related funds could be held by one bot | Refused |
| Opening range | Any bars in the first 15 minutes | All three 5-minute bars required |
| Breakeven stop | Entry + $0.02 | Also covers the fee and the drag, and must be under the price |
| Reversal support votes | A level could count twice | Once; the higher trend is read from daily charts only |
| Double bottom neckline | Could buy on the bar that confirms the second low | Earliest on the bar after it |
| Level fade | Entry mapped from the stock; used the fund itself when the stock was missing | The fund's own price; stands aside |
| Silver Bullet, market filter | Read QQQ on the fill bar | Read it on the bar before |
| Portfolio bots | Missing bars filled forward; fixed USD/ILS rate; splits guessed from the price | Missing bars refused; previous day's rate; published splits only |

The seven pinned functions are in [pinned-functions.md](pinned-functions.md).

## Tests

No broad backtest or history replay was run on this code, so its effect on profit is **unknown**.

| Run | Result | Code it covers |
|---|---|---|
| Reporting, book, replay, gate, broker and setup tests (42 of 76 files) | 654 passed, 8 failed, 12 skipped | This code |
| `test_session`, `test_orb`, `test_reversal`, `test_database_features` | 46 passed | This code |
| Whole suite, once | 932 passed, 31 failed, 14 skipped | Before the accounting work. 22 of the failures were the reporting tests, now fixed |
| Ruff `E9,F`, as in CI | Passed | This code |

The other 30 test files have not been run since the accounting work.

### Known failing checks

| Check | Why |
|---|---|
| 6 cases of `test_original_trading_execution_is_preserved` | Pinned functions changed on purpose. Pins unchanged until the `[ALGO]` review |
| `test_portfolio_panel_trades_only_through_the_reviewed_calls` | Same |
| `test_signed_out_run_draws_the_form_without_importing_the_engine` | Windows socket error 10106 on this computer; also fails on `64ef514` |
| `test_render_cli_writes_a_private_file` | Checks Unix file permissions; also fails on `64ef514` on Windows |

`test_the_loop_keeps_its_container_healthy` depends on timing. It failed once here and once on
`64ef514`, and passed in the last run. The PostgreSQL tests are skipped without `POSTGRES_TEST_URL`.

## Before release

1. `[ALGO]` review of the table above and the pinned functions, then update the pins.
2. A full history comparison (`algo_gate.py --history full --all-days`).
3. The whole test suite and the PostgreSQL tests, in CI.
4. The open items in [follow-ups.md](follow-ups.md). Item 5 can stop a portfolio bot until its data is repaired.
