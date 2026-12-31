# Branch status, 2026-12-29

**This is not a release approval.** Nothing here has been pushed, deployed or connected to a broker.
It covers everything since `64ef514` on `claude/red-team-math-review-383972`, which continues
`review/gate-math-64ef514`: the execution and gate review, the
accounting work (`docs/accounting.md`), and the rest of the [fix plan](fix-plan.md).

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
| Portfolio bots | Missing bars filled forward; fixed USD/ILS rate; splits guessed from the price | One missing bar keeps the last price and holds only that stock's orders; previous day's rate; published splits only; an account whose money does not add up stops |
| Reversal entries in the app | Possible before the open and after the close | Only in the session, like the worker |
| Quotes without a time | Accepted from some sources | Always refused |

The seven pinned functions are in [pinned-functions.md](pinned-functions.md).

### Added on 2026-12-30, after the [Astra and Opus review](astra-opus-review.md)

| Area | Before | Now |
|---|---|---|
| Fund links | One name lookup, a failure meant "ordinary share" | Looked up again after a failure. Until it is known, setups that need the underlying stand aside |
| ANTC, ANTQ and other new funds | Taken for ordinary shares, because Yahoo files them so | Recognized by their name. Long and short funds on one stock are no longer held together |
| SOXL, TQQQ and other index funds | No reference | Levels are read from the plain fund on the same index (SOXX, QQQ, SPY, IWM) |
| Prices | An older price could follow a newer one | Skipped |
| Time | One clock per cycle | Read at each decision |
| Unknown funds | A bot could hold two tickers when nobody knew what one of them follows | Refused until both are known. Manual trades are not limited |
| Live charts | The 6-month chart was kept 6 hours, 1 year 12, 5 years 24, and their "today" with them | Today's part comes from the 5-minute chart at every look, in the worker, the radar panel and an open ticker |
| Scored bots (`*-score`) | Their "2 days" and "5 days" were calendar days: on a Monday Friday was missing | Trading days |
| RSI | 100 while warming up and on a flat price | Unknown while warming up, 50 when flat. A reading of 0 counts as 0, not as 50. **Scores move with it:** 8 of 200 frozen plans, by 3 to 6 points |

## Tests

| Run | Result |
|---|---|
| Whole suite, once, all 83 files | 1,152 passed, 9 failed, 17 skipped |
| Whole suite again on 2026-12-30, with everything below | 1,313 passed, the same 9 failed, 17 skipped |
| Radar worker against replay, 40 sessions | Setups 29 of 29 the same, gap bots the same signals, reversal bots 1 of 16 |
| Algo gate, detection | `BLOCKED: algorithm change detected`, as it must be |
| Ruff `E9,F`, as in CI | Passed |
| Before and after on three funds, October 27 to December 23 | [attribution.md](attribution.md). Too few dates to judge a bot |
| Migration `20261229_01`: up, down, up, `alembic check` | Passed on SQLite only |

Later runs, the replay against the worker and the shared account: [replay-parity.md](../replay-parity.md).

The skipped tests include every PostgreSQL test. There is no PostgreSQL on this computer.

### Known failing checks

| Check | Why |
|---|---|
| 6 cases of `test_original_trading_execution_is_preserved` | Pinned functions changed on purpose. Pins unchanged until the `[ALGO]` review |
| `test_portfolio_panel_trades_only_through_the_reviewed_calls` | Same |
| `test_signed_out_run_draws_the_form_without_importing_the_engine` | Windows socket error 10106 on this computer; also fails on `64ef514` |
| `test_render_cli_writes_a_private_file` | Checks Unix file permissions; also fails on `64ef514` on Windows |

`test_the_loop_keeps_its_container_healthy` depends on timing. It failed once here and once on
`64ef514`, and passed in the last run.

## Before release

1. `[ALGO]` review of the table above and the pinned functions, then update the pins.
2. A full history comparison (`algo_gate.py --history full --all-days`). The one above covers three funds.
3. The whole test suite with the PostgreSQL tests, in CI.
4. The open points in [follow-ups.md](follow-ups.md).
