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
- The modeled tariff assumes the minimum takes precedence for small orders. The US stock cap and regulatory charge pass-through need confirmation against the account statement.
- The long-term portfolio bots pay the order fee but no drag, and say so on the Reports page. Their
  cash depends on it, so this is an `[ALGO]` decision too.
- Journal results (`result_pct`) are the price move of an alert, before any cost.
- Actual broker results are not shown on any page yet; the router uses them for its daily loss limit.
