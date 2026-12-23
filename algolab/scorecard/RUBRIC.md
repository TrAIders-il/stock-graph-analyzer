# Setup scorecard (0-100)

Ranks setup ideas so the best ones are coded and backtested first. **The score is a
priority, not a verdict**: only the backtest, holdout and `algo-gate` decide whether a
setup is kept. Fixed 2026-12-23, before the scores were compared with any results.
Change a weight or cut-off only with a dated note here, never to make one setup look better.

| Part | Points | How |
|---|---|---|
| Matches Murphy's trading rules | 45 | 9 rules x 0-5, judged from the coded rule or spec card |
| Fires often with low risk | 35 | measured (new idea: estimate, then replace with the harness number) |
| Clear enough to code | 10 | 2 each: entry, stop, exit, time window, filters stated as numbers |
| Different from existing setups | 10 | 10 x share of its trades no other setup takes (same ticker and day, entry within 10 min) |

Data or tickers we don't have cost no points. Write the missing logic on the spec card as work to do.

## Murphy, 45 points

Source: John J. Murphy, *Technical Analysis of the Financial Markets*, paraphrased; book pages in brackets.

| # | Rule | 0 | 3 | 5 |
|---|---|---|---|---|
| M1 | Trade with the intermediate trend [408] | ignores or fades it | partly checked | required |
| M2 | Buy dips in an uptrend, near support or a 40-60% retracement [402, 408] | chases or no uptrend | a dip, trend not required | a dip in an uptrend |
| M3 | Entry sits at a real level, gap or named pattern [401-402] | none | one weak level | proven or stacked level, or a full pattern |
| M4 | Wait for the break or reclaim [400-401] | blind touch | partial | confirmed |
| M5 | Volume confirms [ch. 7; 448] | not used | used, weak gauge | required, sound gauge |
| M6 | Stop beyond a valid chart point and outside the noise [397, 403] | no valid stop | one of the two | both |
| M7 | Right conditions: trend or range (ADX), wider market, time of day [384-385, 449] | not checked | one checked | two or more |
| M8 | Reward to risk [398, 408] | 1R or less | 2R | 3R or more |
| M9 | Let profits run [398, 404, 408] | fixed exit at 1R or less | wide fixed target | trails, no cap |

1, 2 and 4 are in-between values. Give the reason for every value.

## Fires often with low risk, 35 points

`35 x sqrt(F x L)`: it needs both. Often but risky, or safe but rare, scores low.

- **F, often**: trades per 100 ticker-days, log scale. 0.5 or fewer = 0, 10 or more = 1.
- **L, low risk**: the lower of
  - stop distance (median % of price): 1% or less = 1, 5% or more = 0;
  - cost drag (0.10% round trip / stop distance): 0.05R or less = 1, 0.25R or more = 0.
    A tiny stop looks safe, but costs and noise eat it.

A bot with fewer than 10 measured trades is marked "low n": F and L are rough.
