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

Written before the result is read, committed with the change, passed with `--evidence`:

```json
{
  "claim": "correction",
  "because": {
    "bot-gap-mgd, bot-gap-score": "Fills now come from the first price after the signal.",
    "stockanalyzer/brokers/": "Exits replace the stop before they sell."
  },
  "tests": {
    "bot-gap-mgd, bot-gap-score": ["tests/test_execution_contract.py"],
    "stockanalyzer/brokers/": ["tests/test_broker_exits.py", "tests/test_broker_ledger.py"]
  }
}
```

The gate lists every name that needs an entry: each strategy whose trades changed, an edited
strategy without a fill, `signals`, `backtest` (a frozen metric fell), `frozen data` (decisions
changed), each edited live-wiring file, and the broker and portfolio code, which no replay reaches.

An improvement adds what has to be fixed beforehand:

| Field | Meaning |
|---|---|
| `family` | Every strategy that could be picked. Holm's correction counts all of them |
| `effect_usd` | The smallest mean difference per session worth a change |
| `min_changed` | Dates on which the two sides must differ. Default 30 |
| `registered` | The date this was written down |

Each named strategy needs: that many changed dates, a Holm-adjusted p under 5%, a mean difference
of at least `effect_usd`, a gain that survives without its best date, and a positive result of its
own. Fewer dates are inconclusive, which is not a pass.

## How often it is wrong

`python algolab/calibrate.py` runs the same code on invented results whose truth is known: quiet
dates, days that move together, heavy tails, a rare large win. It reports false promotions, missed
improvements and inconclusive runs apart. Rerun it after any change to the test, and keep its table
in the pull request.
