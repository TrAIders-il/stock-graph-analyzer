# Open points for review/gate-math-64ef514

The [next cycle](next-cycle.md) supersedes the release order and item 4 below. Both registered
experiments remain observable. The current replay cannot issue a promotion verdict for either.

The seven earlier follow-ups, and what is left of each. [fix-plan.md](fix-plan.md) has the status of
the whole plan.

| # | Follow-up | State | Tests |
|---|---|---|---|
| 1 | Reversal entries before the open, in the app | Done. The app and the worker enter only in the session | `test_exit_protection.py` |
| 2 | The protection thread | Done. It needs no plan or radar assignment, one bad price does not stop the others, it has its own heartbeat, and two marks at once close a position once | `test_exit_protection.py` |
| 3 | PostgreSQL locking | **Tests written, never run.** There is no PostgreSQL on this computer | `test_postgres_integration.py`, with `POSTGRES_TEST_URL` |
| 4 | Live quotes | A quote without a time is always refused. **The age limits (60 s and 300 s) have not been compared with real quotes** | `test_setup_bots.py` |
| 5 | One missing bar stops a portfolio bot | Done. The last price is kept for one missing bar; only orders in that stock wait | `test_portfoliobots_operations.py` |
| 6 | Exchange rate of Momentum 3 Markets | Done in code: the one-time step is recorded and shown as a currency effect. On the copy in the repository it is −$1,280 (−1.21%). **The stored account on the NUC was not measured** | `test_portfoliobots_operations.py` |
| 7 | The broker router | Done against the simulated broker: quote time, owner, database ledger, late commissions. **Not tried on a real paper account, and still connected to nothing** | `test_broker_ledger.py`, `test_brokers.py` |

## To do before release

1. **Run the PostgreSQL tests in CI.** They cover two clients opening one position, two marks closing
   one position, and two clients on one broker ledger.
2. **Record one session of live quotes** and count how often each source is refused at 60 s and 300 s.
   Quotes built from 5-minute bars will often be refused by the router, whose limit is 60 s for all.
3. **Measure the currency step on a copy of the stored Momentum 3 Markets account** before its first
   update on this code, so the step is not read as a loss.
4. **Run the registered shadow comparison once, on its last session** (`python algolab/shadows.py`).
   The design is in `algolab/shadows.py` (`DESIGNS`): two shadows, fixed funds, fixed dates. Any
   other run is exploratory and says so. **Decide before 2027-01-04:** its reversal shadow is judged on
   a replay that does not trade like the live reversal bots, so its verdict would not carry over.
   Drop it, or change how the reversal bots decide first (point 7). The gap shadow has the same
   fault: it changes the volume rule, and the volume of the unfinished bar is exactly what the replay
   and the live bot read differently. **So the registered design cannot give a verdict at all.**
5. **Decide on the 1-month RSI.** It is computed from 22 daily bars and is often far from the real one
   (`algolab/LEARNINGS.md`, 2026-12-30). A fix changes scores, so it is a separate `[ALGO]` change.
6. **Compare with the real trades.** The replay was checked against the worker's code on past
   sessions, not against what the NUC booked. `sh scripts/fetch_trades.sh`, then
   `live_parity.py compare` ([replay-parity.md](../replay-parity.md)).
7. **Decide on the unfinished bar.** Reversal, gap and swing bots act on it live; the replay cannot.
   Either the gap bots read finished bars and the reversal bots also compare the bar's close, or they
   are judged only with `live_parity.py simulate`. An `[ALGO]` change of its own.
8. **Look at the first days of January.** The year-to-date chart then has one to three bars and can
   read fully bullish or bearish, about 8 points of the investor score. Live and replay alike.
9. **Verify the broker on paper**: the list at the end of [brokers.md](../brokers.md). It includes the
   IBKR order linkage and one real statement import.
