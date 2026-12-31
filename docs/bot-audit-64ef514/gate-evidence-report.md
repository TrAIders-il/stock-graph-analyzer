# Gate evidence · implementation report · 2026-12-30

**Status: no bot can be promoted.** This is what has been run, and by whom:

| Part | State |
|---|---|
| "Same sessions for claim and parity" (next section) | **Astra: the new counterexample passed; 180 tests in the three affected files passed in 136 s** |
| Focused archive, evidence, account, gate and parity suite, before that change | **Astra: 207 passed in 145 s** |
| `algo_trace` loaded directly as a pytest plugin | **Astra: passed**, line traces were written |
| First parity runs on real minute bars | **Measured, no promotion**, see below |
| "Three gaps closed" (below) | **Astra: included in the 207 passing tests.** Negative controls and a stubbed rows-to-verdict integration test passed |
| Linter, whole suite, `algo_gate.py` in confirmed mode | Targeted Ruff `E9,F` passed; whole suite and a real confirmed-mode gate run were not run |

Offline tools, tests and docs only. No setup, parameter, router, database, live instance or deployment
was touched for this task. The worktree already held other uncommitted edits, which are still there.

## Same sessions for claim and parity, 2026-12-30 (Astra verified)

| Counterexample | Before | Now |
|---|---|---|
| Worker and replay part on the claim's first day. The parity run is started again one day later. It has 29 matching signals and every session of its own, shorter window | The bad day appears nowhere, parity passes | HOLD, both windows are named |
| The same file for exactly `first_session` to `last_session` | Passes | Passes |
| A correction with a parity file for other days, or with none | Not held | Not held |

- **Fix.** `read_parity` now returns the file's window. `other_window` asks for exactly the claim's first and
  last session, and `judge` holds an improvement otherwise. A window that is too long is held as well.
- **Comment corrected.** It said that worker and replay agree by design in a missing minute. That holds at most
  where all five minutes of a bar are absent and the worker walks the assumed path. Where only some are, it is
  shown a bar built from the others, so the gap can cause a difference or hide one.
- **Older files are void.** The edit of `algo_evidence.py` changes the code ID of parity and account files.

Changed: `scripts/algo_evidence.py`, `scripts/algo_gate.py`, `docs/algo-gate.md`, this report, and tests. New:
`test_parity_must_be_for_exactly_the_claims_sessions`. The fixtures in `test_algo_evidence.py`,
`test_algo_gate.py` and `test_account_check.py` now carry a window.

## The data blocker, measured by Astra

There are four 1-minute files on this computer, all from Yahoo, December 3 to 30. Of the 18 finished
sessions from December 3 to 29, this many have every minute:

| Fund | Complete sessions of 18 |
|---|---:|
| SOXL | 17 |
| SNXX | 16 |
| SNDQ | 8 |
| NBIZ | **0** |

- **NBIZ also lacks whole five-minute bars:** 72 of 78 on December 29.
- **A missing minute is no proof that nobody traded.** The [NYSE closed at 13:00 on December 24](https://www.nyse.com/trade/hours-calendars). Yahoo's raw
  download (`keepna=True`) has blank rows without volume from 12:46 to 12:59 for NBIZ, and for the heavily
  traded SOXL too.
- **Adding up volumes doesn't settle it.** The 1-minute and 5-minute volumes seem to match exactly, but both come
  from Yahoo. A minute it never delivered can be missing from both.
- **So coverage really is too thin.** The 29 signals and the rule on missing minutes stay as they are. The `etf`
  universe contains NBIZ, so with these bars no claim on it can be shown.
- **No other source is at hand.** A Finnhub key is configured, but that doesn't show that its free plan has
  historical 1-minute bars. Nothing was bought, requested or fetched for this.

## Three gaps closed, 2026-12-30 (Astra verified targeted tests)

This replaces what the older sections below say on these points.

| Counterexample | Before | Now |
|---|---|---|
| 29 exact targets and one stop that cost the worker 0.2 R. The claim's trades all leave at a stop and gain $4 a session | One average for all exits: 0.02 R, about $2. The gain passes | Stops are charged 0.22 R, $22 for the two sides. HOLD. The same gain at targets passes, and so does a $30 gain at stops |
| A 5-minute, daily or weekly bar from before the window has two values | Ignored | HOLD, with the number, the day, the symbol and the chart |
| Account file missing, cut short, empty or made from other rows, through `algo_gate.main` to the verdict | Tested in pieces only | HOLD, exit code 1, no crash. A clean file reaches "PASS: improvement shown on this history" |

- **Drift.** Each trade is charged the widest gap seen for its own kind of exit. A kind seen on fewer than 29
  days is charged at least all that a match permits. The 95% interval over days is gone: days move together,
  so it claimed too much. 29 is the number the file already asks for, not a new one.
- **Disputed bars.** There is no lower limit, because the first session reads a year of daily and five years of
  weekly bars. Bars after the window hold nothing: worker and replay cut every chart at the moment of the
  decision (`Feed.frame`, `asof.asof_reports`).
- **Whole path.** The rows file, `account_check.py` as its own process, `read_account`, the drift recount,
  `judge` and the verdict are real. Git, probe, test suites, replay, parity file and the claim's age are stubs.

Changed: `scripts/algo_evidence.py` (`drift`, `charge`, `with_drift`, `drift_note`, `_read_parity`),
one message in `scripts/live_parity.py`, `tests/test_algo_evidence.py`, `tests/test_account_check.py`,
`docs/algo-gate.md`, `docs/replay-parity.md`, `algolab/LEARNINGS.md`, this report.

## First parity runs on real minutes

| Funds | Sessions | Result |
|---|---|---|
| SNXX, SNDQ | December 4 | Six trades on the same signals, with small differences in net dollars. One losing `rev-strong-touch` trade only the worker made |
| NBIZ | December 3 to 30 | **No session with every minute** in the fetched 1-minute bars |

One day shows that the program works. It proves no bot and says nothing about how far stops slip.

## What was wrong, and what should happen now

| # | Counterexample in the old code | Now |
|---|---|---|
| 1 | Sessions after June 30, 2027 vanished from the shadow report. Gap shadows lacked the "not live" warning | They are listed as `after`. Both shadows read "exploratory" and carry `promotes: False`. December 31 is known data, January 4 the first prospective session. Designs, IDs and family size are unchanged |
| 2 | `MATCHED` was a constant, so any later version of `xfade-dbl-bottom` stayed approved. Five matches allow up to 45% disagreement | A parity file bound to code, bars and all sessions of its window. It needs 29 independent signals and no trade that differs. Copies and second funds on a stock add none |
| 2 | An entry 301 seconds later, in the next bar, was "the same". So was an entry 0.12 R away | Same five-minute bar, prices within 0.10 R of planned risk, money within 2% |
| 3 | `registered: 2020-01-01` passed on any data | The commit that froze the rule must predate the first judged session, be on a remote branch, and `stockanalyzer/` must not have changed since. New sessions add up to one verdict, earlier ones never count |
| 3 | Any passing test could be cited for any change | Each names the changed code it covers and why. A `regression` is run on the base and must not pass there. An `invariant` may hold on both sides |
| 4 | At an entry of 100.004 the router buys 10 shares and the shared account 9. Reported as agreement | Each order is compared on answer, reason, shares, settled and unsettled cash, and cents |
| 4 | A fault in `costs`, `etf_links` or `settles` showed on neither side | A third account in decimals imports no app rule. Six deliberate faults test it |
| 5 | Winners bought below their bar's open and stops at the exact stop price counted as fact | The gain is judged again without those winners and with stops sold at the low of their bar. If it then fails, it is "uncertain" |

Missing evidence ends in HOLD, never in a rejection of the setup. Corrections need neither parity nor
time order.

**Negative controls** (`tests/test_algo_evidence.py`): known deterioration, unchanged bot, deleted losing
dates, a gain from unseen fills, a stop below its price and a skipped test. A positive control must pass.
Low-cash and bank-holiday cases are in `tests/test_account_check.py`.

## Corrected after Astra's audit, 2026-12-30

This replaces what the table above and the gaps below say on these points. Astra ran 283 targeted tests
on the version before it. The code of this section is part of the 200 tests that passed since.

| Before | Now |
|---|---|
| A regression test that could not run on the base was accepted | It must fail an assertion there and pass on the change |
| One minute bar made a session count for parity | Every minute is asked for, and missing ones are named |
| Any edit in `stockanalyzer/` held a claim, none outside it did | Sorted by who runs the code: the worker, only the replay and gate, or can't be told ([algo-gate.md](../algo-gate.md)) |
| "0 orders differ in cents" over +0.72 and +1.01 | The gap and its cause are printed. On December 9 it is one order: 17.035 bought at 17.04, 58 shares, $0.29 |
| A missing cash or net value was skipped | It counts as a difference |
| Orders after 2027-12-23 stopped with an error | HOLD, with the days covered |
| 29 signals "rule out 10% disagreement at 95%" | A floor for coverage. Signals of one day are not independent |

## Archive, trace, account and drift, 2026-12-30

This replaces what the rest of the report says on these points. Astra ran five test files on the
version before the fixes below: **154 passed, 28 failed**. With the fixes the same five files gave **200
passed in 134 s**, again run by Astra.

**The 28 failures were one fault in the gate, not old fixtures.** `judge()` wrote the replay's own
account over its `account` argument. Every improvement claim would have crashed (exit 2, never a pass),
and the independent check was never read. The fixtures were right and are unchanged.

| Counterexample | Before | Now |
|---|---|---|
| An improvement with a clean account check | Crash, `KeyError: 'problems'` | Judged on that check |
| The check is empty, of the wrong type or lacks a field | Crash | HOLD, "can't be read" |
| A sealed file says `"differ": null` | Read as "no differences" | HOLD, unreadable |
| The replay's shared account has a NaN or lacks a side | NaN looked like "did not fall", a lost side crashed | HOLD, corrections too |
| Worker and replay both traded zero shares | "The same", then a division by zero | Not a match, HOLD |

What the earlier session added, now read line by line:

| Part | What it does |
|---|---|
| `parity_archive.py` | Downloads add up, conflicts are listed, evidence reads a frozen copy |
| `algo_trace.py` | Records the lines each named test runs. A test that runs no changed line proves nothing |
| `account_check.py --evidence` | Router, shared account and an account worked out by hand, on both sides |
| `with_drift` | Charges the gain with the dollars by which matched trades differ |

## Where I departed from the task

- **Reserved cash** is not compared. Simulated orders fill at once, so none is ever waiting.

## Changed paths

- New: `scripts/algo_evidence.py`, `scripts/algo_trace.py`, `scripts/parity_archive.py`,
  `tests/test_algo_evidence.py`, `tests/test_parity_archive.py`, this report.
- Edited by the last fixes only: `scripts/algo_gate.py`, `scripts/algo_evidence.py`, their tests,
  `tests/test_account_check.py`, `docs/algo-gate.md`, `docs/replay-parity.md`, `algolab/LEARNINGS.md`.
- Edited, on top of earlier uncommitted work:
  - `scripts/`: `algo_gate.py`, `algo_economics.py`, `algo_replay_ab.py`, `live_parity.py`, `account_check.py`
  - `algolab/`: `shadows.py`, `LEARNINGS.md`
  - `tests/`: `test_algo_gate.py`, `test_account_check.py`, `test_live_parity.py`, `test_shadows.py`
  - `docs/`: `algo-gate.md`, `replay-parity.md`, and `README.md` in this folder
- **Still to edit:** `.claude/skills/algo-gate/SKILL.md` (write access was not granted). It should mention
  `--parity`, `covers` and the commit before the first session.

## Commands to run

**Astra ran both commands** for "Same sessions for claim and parity": the new test passed, then all 180 tests
in the three affected files passed in 136 s. Targeted Ruff `E9,F` also passed.

```powershell
python -m pytest -q tests/test_algo_evidence.py::test_parity_must_be_for_exactly_the_claims_sessions --tb=short
python -m pytest -q tests/test_algo_evidence.py tests/test_algo_gate.py tests/test_account_check.py --tb=short
```

**For the three gaps, the first command was run by Astra: 207 passed in 145 s.** It is the set of the 200, with 7 new cases.
Two files hold every new or changed test, so the second command is the quick check.

- `test_algo_evidence.py`: `test_one_slipped_stop_is_not_averaged_away_by_many_exact_targets`,
  `test_what_is_charged_is_the_widest_gap_of_that_exit`,
  `test_a_bar_with_two_values_that_a_decision_may_have_read_holds_the_evidence`,
  `test_the_evidence_says_how_many_dollars_matched_trades_differ_by`
- `test_account_check.py`: `test_a_clean_account_file_goes_all_the_way_to_the_verdict`,
  `test_an_account_file_that_shows_nothing_holds_the_verdict_and_never_ends_in_an_error` (4 cases)

```powershell
python -m pytest -q tests/test_parity_archive.py tests/test_algo_evidence.py tests/test_account_check.py tests/test_algo_gate.py tests/test_live_parity.py --tb=short
python -m pytest -q tests/test_algo_evidence.py tests/test_account_check.py --tb=short
```

The rest is from the earlier sections:

```powershell
python -m pytest tests/test_algo_evidence.py tests/test_algo_gate.py tests/test_algo_economics.py tests/test_algo_replay_ab.py tests/test_live_parity.py tests/test_shadows.py tests/test_account_check.py
python -m ruff check scripts algolab tests
python scripts/algo_replay_ab.py --base e9cbcaa SNXX SNDQ --all-days --from 2026-12-04 --to 2026-12-04 --rows .local/rows-04.json
python scripts/account_check.py .local/rows-04.json
python scripts/account_check.py .local/rows-04.json --evidence .local/account-04.json
python scripts/algo_replay_ab.py --base e9cbcaa SNXX SNDQ --all-days --from 2026-12-09 --to 2026-12-09 --rows .local/rows-09.json
python scripts/account_check.py .local/rows-09.json
```

The two smoke days only show that the programs work together. They prove nothing about any setup.

## Remaining gaps

- **No bot can be promoted today.** No parity file with 29 signals exists. NBIZ is in both the `fast` and the
  `etf` universe and has no session with every minute, so neither can be proven while one missing minute holds.
- **One disputed bar holds every later window of its folder.** That is the safe reading, and it may be too
  strict: Yahoo may revise volumes often, and a 1-minute bar from before the window is read by nothing.
  Count the conflicts of the next downloads before narrowing it.
- **One slipped stop holds a bot.** The worker sells up to 30 seconds after the replay. If one matched
  exit is over 0.10 R away, the bot is "uncertain". Real stops may do this often. Measure it before you
  loosen anything.
- The "29 of 29" and "0 of 121" results predate these rules and must be measured again.
- Git dates can be set by the author. Compare the push time on GitHub. The parity file's ID shows edits,
  not a deliberate forgery.
- **Rare exits cost a claim a lot.** Few bots reach 29 days with a stop, so most claims pay 0.22 R per stopped
  trade. The widest gap seen is no limit either: the next stop may slip further.
- A trace shows that a changed line ran, not that the test checks its result. Other processes are not seen.
- The whole path has not run with a real replay. The new test covers it from the rows file to the verdict.
- Fills are still the replay's. Nothing here shows that a live order would have been filled.

## Next paper task

Which minutes NBIZ lacks has been looked at, see "The data blocker": Yahoo's bars can't say whether nobody
traded or nothing was delivered. The owner has to decide where minute bars come from, or which universe a later
claim names. That universe must be fixed before its first session, never chosen because it passes.
Keep loading bars at least every three weeks, and count disputed bars and slipped stops as they come in.
Start no setup experiment before that.
