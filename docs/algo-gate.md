# What the algorithm gate judges

`scripts/algo_gate.py --confirmed-algo-change` answers two questions and never mixes them.

| Question | How it is answered | What it allows |
|---|---|---|
| **Is the change correct?** | Everything that moved is explained and pinned by a test that passes. The replay covered every usable day of its history. | `PASS: execution correctness only, no profitability approval` |
| **Is it an improvement?** | Only when the change claims it, and only for the strategies it named beforehand. | `PASS: improvement shown on this history, ready for review` |

A correction may lower the historical profit and still be right: the old profit came from fills
that could not have happened. The gate then prints what the correction cost, including the net R
and win % rule, as the first thing you read. It does not hold the change for it. Merging stays
your decision.

A strategy that did not move is not judged. One that never traded is listed as "nothing to judge".

## The evidence file

An improvement claim names its `universe` beforehand (`fast`, `etf` or `full`) and is judged only
on that one, with `--all-days`. Use `etf` for the day-trade bots: `full` is eight ordinary shares
out of twelve. Names in the family must be distinct, the effect finite and positive, the minimum a
positive integer, and the registration date valid.

The account check uses the finished-bar subset. The default router eligibility check is separate from
portfolio P&L and does not simulate a broker. `scripts/account_check.py` does: it runs the same orders
through the real router and the in-memory broker. Each program is held against an account worked out
by hand on its own prices, order by order: answer, shares, cash and net. A missing value counts as a
difference. The two programs may still earn different dollars, because the broker's prices are whole
cents: the report gives that gap and what rounding explains. Holidays are written down for sales from
2026-10-01 to 2027-12-23. Outside those days it ends in HOLD. Its fills are the replay's, so it says
nothing about fills. See the [review and next cycle](bot-audit-64ef514/next-cycle.md).

Passed with `--evidence`. A correction commits it with the change. An improvement commits and pushes
it before its first judged session (see below):

```json
{
  "claim": "correction",
  "because": {
    "bot-gap-mgd, bot-gap-score": "Fills now come from the first price after the signal.",
    "stockanalyzer/brokers/": "Exits replace the stop before they sell."
  },
  "tests": {
    "bot-gap-mgd, bot-gap-score": [{
      "test": "tests/test_execution_contract.py::<test>",
      "kind": "regression",
      "covers": ["stockanalyzer/replay.py::<changed function>"],
      "why": "The old code filled at a price from before the signal."
    }],
    "stockanalyzer/brokers/": [{
      "test": "tests/test_broker_exits.py",
      "kind": "invariant",
      "covers": ["stockanalyzer/brokers/router.py::<changed class or function>"],
      "why": "Shares sold never exceed shares held, whatever the order of events."
    }]
  }
}
```

`covers` must name code that the static scan saw change. A `regression` test is also run against the
base and must fail an assertion there. An `invariant` may hold on both sides, so a correction can rest
on one. A test that cannot run on the base (a missing import, an error, a skip) caught no fault: assert
the fault through names the base has, or cite an invariant and say why.
A named test must pass in the candidate run. A file containing skips cannot prove full coverage, so
name the specific passing test.

The gate lists every name that needs an entry: each strategy whose trades changed, an edited
strategy without a fill, `signals`, `backtest` (a frozen metric fell), `frozen data` (decisions
changed), each edited live-wiring file, and the broker and portfolio code, which no replay reaches.

An improvement adds what has to be fixed beforehand:

| Field | Meaning |
|---|---|
| `family` | Every strategy that could be picked. Holm's correction counts all of them |
| `universe` | The tickers it is judged on: `fast`, `etf` or `full` |
| `effect_usd` | The smallest mean difference per session worth a change |
| `min_changed` | Dates on which the two sides must differ. Default 30 |
| `registered` | The date this was written down. Text only, it proves nothing |
| `first_session`, `last_session` | The sessions it is judged on |

Each named strategy needs: that many changed dates, a Holm-adjusted p under 5%, a mean difference
of at least `effect_usd`, a gain that survives without its best date, and a positive result of its
own. Fewer dates are inconclusive, which is not a pass.

An improvement is held, never rejected, when one of these can't be shown:

- **The rule came first.** The commit that froze the fields above (all but `registered`) is older than
  the open of `first_session` and is on a remote branch. Git dates are the author's own, so compare the
  push time on GitHub before you approve. What changed since the freeze is sorted by who runs it:

  | Changed since | Verdict |
  |---|---|
  | Code the radar worker imports | Another rule. Freeze again, with a `first_session` still to come |
  | Code only the replay or the gate imports | The sessions stay, measured anew. Rerun replay and parity, and give the reason per file in `remeasured: {"path": "why"}` |
  | `app.py`, the requirement files, data files in `stockanalyzer/`, or anything there if the worker is gone | Can't be told apart, so it holds |
  | Screens, reports, docs, comments | Nothing |

- **Only its own sessions count.** They may be added one at a time. The gate says "Collecting" until
  `last_session` and then gives one verdict. Earlier sessions, missing ones and dropped dates hold it.
- **The replay trades like the worker.** Pass `--parity` with a file of `live_parity.py simulate
  --evidence`. It is bound to the code, the package versions, the bars and every session of its window,
  and any edit voids it. The window must be exactly `first_session` to `last_session`: a file started a
  day later would leave out a trade that differed that day. Every regular-session minute must have a bar. It needs 29 distinct signals that
  agree and no trade that differs. That is a floor for coverage, not a confidence level: signals of one
  day move together. A signal is one stock on one day: a second fund on it adds none, and a scored copy
  also needs its base proven. Gap and reversal bots stay inconclusive,
  because live they read an unfinished bar.
- **The gain does not hang on what a five-minute bar can't show.** It is judged again without winners
  bought below their bar's open, and with stops sold at the low of their bar. If it then fails, it is
  reported as uncertain.
- **The gain is larger than what worker and replay differ by.** Trades that match may still earn
  different dollars. The parity file measures how much, apart for stops, targets and closes. Each changed
  trade is charged the widest gap seen for its own kind of exit. A kind seen on fewer than 29 days is
  charged at least everything a match permits, about 0.22 R. This is no confidence bound, because days
  move together. If the gain then fails, it is uncertain.
- **An independent account agrees.** The gate runs `account_check.py --evidence` on the rows of its own
  replay, both sides. The file is bound to those rows, the manifest and the code. A missing, unreadable,
  edited or incomplete file holds the claim, and so does a bot whose orders it never saw. The replay's own
  shared account does not count as this check.

A correction needs none of these. It does need the replay's shared account with usable dollars, and its
named tests are traced: each must be seen to run a changed line of the code it covers.

## How often it is wrong

`python algolab/calibrate.py` runs the same code on invented results whose truth is known: quiet
dates, days that move together, heavy tails, a rare large win. It reports false promotions, missed
improvements and inconclusive runs apart. Rerun it after any change to the test, and keep its table
in the pull request.
