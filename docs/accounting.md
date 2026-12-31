# How a trade's profit is counted

One contract, in `stockanalyzer/costs.py`, for the paper book, the reports, the exports, the
replay and the Algo Gate:

```
net = gross - commission - execution drag
```

- **Gross** is the move between the raw fills times the shares. The fill price is never adjusted.
- **Commission** for USD shares and ETFs is $0.01 per unit with a $2.50 minimum per order. A round trip of 500 shares costs $10.
- **Execution drag** is the modeled spread and slippage: $0.02 a share or 0.10% of the entry
  price, whichever is more, for the buy and the sell together.
- **Net R** is net dollars divided by the original risk, `(entry - first stop) x shares`. A stop
  that was moved later does not change it.

Each cost is charged once, beside the fill. It is recorded with the trade when it opens
(`fee_usd`, and `drag_per_share` in the snapshot).

## Example: $1,000

Bought at $100 (10 shares, stop $95, target $110), sold at the $110 target.

| | Dollars |
|---|---:|
| Gross: 10 x ($110 - $100) | $100.00 |
| Commission: $2.50 + $2.50 | -$5.00 |
| Execution drag: 10 x $0.10 | -$1.00 |
| **Net** | **$94.00**, 9.40% |
| Net R: $94 out of the $50 first at risk | 1.88R |

`tests/test_accounting.py` checks this example, and that the same fills give the same net dollars
in the database, the book, both reports, the trade list, the export, `trade_query`, the replay, the
setups harness, the gate and `algolab/analyze.py`.

## Which costs a number has paid

`PnL.basis` (`cost_basis` in the exports, "costs in net" on the screen):

| Basis | What it is | Commission | Drag |
|---|---|---|---|
| `modeled` | Paper trade opened under the current contract, bots and manual | booked | booked |
| `fee only` | Older paper trade, from when only the fee was booked | booked | unknown |
| `no costs` | Oldest paper trades | none | unknown |
| `actual` | Broker executions (`brokers.router.realized`) | what the broker charged | inside the fill prices, never added |
| `normalized` | A comparison, not a result | modeled | modeled |

**Older trades keep the profit they were booked with.** An unknown drag is empty, not zero, and
the reports say how many trades have none. An older position still open closes the way it was opened.
Some older managed exits (`eod`, `weekend_flat`) have $0.02 a share taken off their exit price;
current trades never do.

**Comparing older with newer trades** is only fair at the same costs. `costs.normalized_pnl` reprices
raw fills under today's costs. It is shown only under that name: the cost table of
`algolab/analyze.py` (booked dollars stand beside it) and the replay A/B, which prices both trees alike.

## Positions still held

- **Portfolio panel and replay card:** as if sold now, so the whole fee and drag are paid.
- **Daily and range reports:** only the buy is paid, half of each. The other half belongs to the day
  it is sold, so the days add up to the booked net, once.

A daily report saved before this contract is not rewritten.

## Entry and reporting

- The entry gate deducts commission and modeled drag from the target and adds both to stop risk. The required net target is twice the commission.
- A broker execution with missing commission carries a provisional estimate until its report arrives. Actual fill prices include spread and slippage.
- The commission counts a fraction of a share as a whole one, once per order: 250.1 shares cost $2.51.
- The modeled tariff assumes the minimum takes precedence for small orders. The 2% cap on US stocks (and whether it covers ETFs) and the pass-through of regulatory charges need confirmation against the account statement. SEC and TAF charges are not modeled.
- The long-term portfolio bots pay the order fee but no drag, and say so on the Reports page. Their
  cash depends on it, so this is an `[ALGO]` decision too.
- Journal results (`result_pct`) are the price move of an alert, before any cost and without a size.
  They grade the alert, not an account. See below.
- Actual broker results are not shown on any page yet; the router uses them for its daily loss limit.

## One account for all bots

Each bot has its own paper money, so adding the bots up says what nobody could have earned.
`scripts/algo_replay_ab.py` also walks their orders through **one** cash account of $10,000:

- Whole shares within the bot's stake, minimum commission and drag paid, trades that no longer pay left out.
- Cash is reserved with half the commission at the order. Money from a sale buys again on the next
  bank day (T+1, with bank holidays).
- One position per ticker and per underlying, whichever bots ask. The reason of every refusal is counted.
- Orders of one moment are ranked by a rule fixed beforehand, never by name or outcome.
- Bars, bots, links and rules are frozen in a manifest before a result exists.

The report gives two lines. **Finished-bar bots** are the ones the replay trades like the app does.
**All live bots** adds the gap and reversal bots, whose replay is not the app's
([replay-parity.md](replay-parity.md)), so it is for comparison only.

A test checks the account against a second ledger that shares no code with it, on random busy days.

Not in it: a refused bot's next signal where the bot does not list one, the price moving because
of the order, and swing trades held overnight.

## Trades, ideas and win rates

An **idea** is one trading opportunity: the underlying, the direction, the setup and the moment of
the signal (`trades.idea_id`). Two bots, or a share and its 2x fund, that act on one signal are one
idea. A day trade's moment is its 5-minute bar; a swing plan's is its day. The older `cohort_id` is
narrower: copies of one exact plan with the same prices.

The range report gives the two win rates apart, each out of its own count:

- **Win % (trades)**: closed trades that made money, out of closed trades.
- **Win % (ideas)** and its likely range: ideas that made money, out of ideas.

The likely range counts days, because ideas of one day share that day's market. In simulation it
holds the true rate 94% to 99% of the time. The range used before held it 72% to 85% of the time when
ideas of a day moved together. It needs two days, and it is wide on purpose when there are few.

## How an alert is judged

`papertrade.judge_outcome` reads finished daily bars after the day of the alert:

- The open comes first. A gap under the stop is sold at the open; a gap over the target at the target.
- Inside a day the stop counts before the target.
- A breakout that fills at or beyond its own stop or target was never a trade: `invalid_fill`, left
  out of the win rate.
- A win is a result above zero, whatever ended it.
- A missing session stops the judging there, and the page names it.
- An alert whose own day already touched its stop or target is marked. A daily bar cannot say whether
  that came before or after the alert.

Alerts that were already final keep the result they were given.
