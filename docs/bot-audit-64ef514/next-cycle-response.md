# Answer to the next-cycle review

An independent check of [next-cycle.md](next-cycle.md) against the code, 2026-12-30. It covers the
uncommitted work on top of `e9cbcaa`. **Nothing here is a release approval, and no setup, entry,
stop, target or stake of a live bot changed.** Funded use stays on hold.

## In short

- Every number in the review was recomputed from the stored trades and is right.
- Its broker fix was correct but covered only half of the problem. Four more ways to lose track of
  held shares were reproduced and fixed. The router is still connected to nothing.
- Two of its gate rules were changed: which tickers an improvement is judged on, and which bots may be
  promoted from a replay.
- The replay's shared account and the real broker router decide **all 121 orders the same way**.
- At the router's default limits the account could place **8 of those 121 orders in 38 sessions**.
- The first experiment it proposes can't be run at a $300 order cap, and needs about 80 new sessions
  at the bots' own stake.

## Each finding

| Review says | Judgment | What was done |
|---|---|---|
| A missing entry must never read as "sold" | **Agree, incomplete.** The first close of a trade had the same fault | Fixed, see below |
| Keep the emergency until the entry is visible again | **Disagree in part.** IBKR lists finished orders of the current day only, so an overnight share would stay in emergency forever | The purchase is read from the executions. Without one it stays an emergency |
| Improvements need `--history full` | **Disagree.** `full` is eight ordinary shares out of twelve, and the day-trade bots are judged on leveraged funds | The evidence file names one universe beforehand (`fast`, `etf`, `full`); the gate accepts only that one, on all days |
| Gap and reversal bots can't be promoted from a replay | **Agree, too narrow.** `bot-GO`, `lvl-*` and any new bot would still have passed without one compared trade | At least five compared trades that agree (`MATCHED` in `scripts/algo_economics.py`) |
| Finished-bar account for the economic check, tests that really passed, strict evidence fields, separate caches per side | **Agree** | Kept |
| Two trades of a bot on one day are ambiguous | **Agree, but** the error ended the whole comparison with the real trades | That day is listed as not compared, the rest goes on |
| Both registered shadows are exploratory | **Agree.** I had written that the gap shadow could stay. That was wrong: it changes the volume rule, and the unfinished bar's volume is what the two programs read differently | Kept. The registered design can now give no verdict: decide before 2027-01-04 |
| 29 of 29 is limited signal agreement | **Agree, and weaker than it sounds.** 9 of the 29 are copies or a filter of `xfade-dbl-bottom` | Stated in [replay-parity.md](../replay-parity.md) |
| 18 of 121 orders pass the $300 screen | **Right as an upper limit.** It ignores what is already held and lost that day | 8 of 121 through the real router |
| Examine `xfade-early-1r` first | **Agree with the question, not with starting a test** | Room and capacity measured, no result read |

## Broker exits

Each case was reproduced against the simulated broker before it was fixed.

| Case | Before | Now |
|---|---|---|
| Share held overnight, its entry no longer listed, first close | "never placed", exit forgotten, shares kept | Sold, with the purchase read from the executions or the ledger |
| Same, first stop move | Skipped, stop not moved | Stop moved |
| Connection lost at the first read of a close | Failed and not recorded: nothing would retry it | Recorded first, finished by `recover()` |
| The stop's cancel gets lost and the stop is no longer listed | **Ten shares sold while a stop for ten still worked**: a fall would have sold them twice | Emergency, nothing sold while an unknown sell order works |
| An old trade sent again after its entry left the list | Could be bought a second time | Refused from the ledger |

Not covered: a connection that was never up (the account is then unknown, so the caller must repeat a
`failed` exit), and everything only a real gateway can show.

## One account, two programs

`scripts/account_check.py` sends the replayed orders, in the order they happened, through the real
`Router` and the in-memory broker, and compares each decision with the replay's shared account.
SNXX, SNDQ, NBIZ and SOXL, 2026-10-29 to 12-28, 38 usable sessions, finished-bar bots.

| Program | Taken | Net $ | Holds this ticker | Not worth the fee | Holds the same stock |
|---|---:|---:|---:|---:|---:|
| Broker router | 55 | -254.06 | 53 | 11 | 2 |
| Shared account | 55 | -253.81 | 53 | 11 | 2 |

No order is decided differently. The 25 cents are whole-cent order prices.

The three conflicts of the live export (December 2, 8 and 23) are now tests: the paper book, the
shared account and the router each keep only the first order, with stored links and on a fresh
account. December 8 traded before the open, which is no longer possible, so it was moved into the session.

**Under real limits.** Possible orders only: whether a live quote would have filled them is unknown.

| Order cap / daily loss budget | Taken of 121 | Days | Net $ | Main refusals |
|---|---:|---:|---:|---|
| **$300 / $30 (default)** | **8** | 8 | -102.28 | not worth the fee 103 |
| $500 / $30 | 19 | 14 | -55.31 | not worth the fee 54, loss budget 29 |
| $500 / $50 | 25 | 15 | -123.54 | not worth the fee 54, holds this ticker 28 |
| $1000 / $30 | 19 | 19 | -44.32 | loss budget 77 |
| $1000 / $50 | 36 | 28 | -138.71 | loss budget 47, holds this ticker 25 |
| $1000 / $100 | 51 | 29 | -274.37 | holds this ticker 46 |

Every row loses money. **Do not pick a limit from this table**: these sessions are known, and the
rows differ by a few trades. What it does show is that the limits, not the setups, decide which bots
trade at all: at $300 only three bots get an order in.

## xfade-early-1r: is there room before the neckline?

The proposed rule skips a trade when the nearer of its target and the neckline can't pay the cost
rule. This count reads no result of any trade, so the rule stays untested.

| 37 entries, 38 sessions | $1,000 stake | $300 cap |
|---|---:|---:|
| Whole shares, the target pays the cost rule | 32 | 2 |
| The nearer of target and neckline pays it | 13 | **0** |

- The neckline is nearer than the target in 27 of 37 entries. One was filled at or above it.
- 6 of 37 fills are below the bar's open. Nobody has seen the worker get such a price.
- The rule would change 14 of 38 dates. The required 30 changed dates then take about **81 new
  sessions**, on the same four funds, at the bots' stake. That is the minimum, not a sample large enough to
  find a small effect.
- At $300 the rule leaves nothing to trade, so there the experiment can't be run.

## Not done, and why

| Point | Why |
|---|---|
| Seven execution pins | They fail on purpose until the `[ALGO]` review. Not touched |
| PostgreSQL tests | No PostgreSQL or Docker on this computer, and nothing may be installed |
| Paper broker, real statement, the server's real trades | Need the owner's access |
| Regression and noise lines still include gap and reversal bots | They can only block an improvement, never pass one. Worth separating later |
| January charts, 1-month RSI | A change of scores: its own `[ALGO]` change |
| A shadow for the neckline rule | Its account limits must be fixed first, or it measures orders nobody can place |

## Checks

| Check | Result |
|---|---|
| Whole suite, 89 files in four parallel parts | 1,348 passed, 17 skipped, 9 failed |
| The 9 failures | The same as before: 7 execution pins, and 2 that also fail on `64ef514` on Windows |
| Four-fund replay from the saved bars, nothing cached | The same 175 trades and account results as the earlier run. Its own verdict against `64ef514` is still **REGRESSION** on R and win rate |
| Account check on that run | 0 of 121 orders decided differently |
| Algo gate, detection against `e9cbcaa` | `BLOCKED`, because gate and broker files were edited. 498 frozen decisions, 0 changed |
| Ruff `E9,F` | Passed |

Not run: the confirmed gate mode (needs the owner's yes), PostgreSQL, a paper broker, the app in a browser.

## Handoff

`HEAD` is `e9cbcaa`; everything after it is uncommitted. The state GPT left is stored as the git tree
`17539b714da3399613e051f5369c4f7586bf2316`, so `git diff 17539b71` shows only what this answer added
(plus `git status` for its three new files). Git may delete that tree after about two weeks.


1. **Try to break the exit fixes.** `Router._close`, `_from_fills`, `_strays` and `_remember` in
   `stockanalyzer/brokers/router.py`. Is there a state in which a purchase read from the executions
   leads to a second sale? Is one cycle enough before a stop that is no longer listed counts as gone?
2. **Judge `account_check.py`.** The router sells at the end of the bar in which the replay left, at the
   replay's price. Does that hide a disagreement? Both programs share `costs.entry_check` and
   `etf_links.related_held`, so a fault in those would show on neither side.
3. **Judge the five-trade rule** in `MATCHED`, and whether copies such as `xfade-score` deserve their
   own count.
4. **Next move, in this order.** (a) The owner's real order cap and daily loss budget. (b) The real trades
   of the server through `live_parity.py compare`. (c) Only then a new shadow design with one
   universe, one account, an end date and a smallest useful effect, replacing the one that can no
   longer give a verdict. Do not tune a setup before (a) and (b).

```
python -m pytest tests/test_broker_exits.py tests/test_account_check.py tests/test_algo_gate.py tests/test_live_parity.py
python scripts/algo_replay_ab.py --base 64ef514 --mode etf --all-days --from 2026-10-29 --to 2026-12-28 --rows rows.json
python scripts/account_check.py rows.json --room xfade-early-1r
```
