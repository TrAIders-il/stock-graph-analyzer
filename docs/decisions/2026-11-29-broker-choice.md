# Decision: IBKR first, behind a broker-neutral interface

- **Date:** 2026-11-29
- **Status:** accepted
- **Research:** `docs/plans/2026-11-29-broker-integration-plan.md` (full comparison,
  sources) and `docs/plans/2026-11-29-broker-report.html` (the same as a page)
- **Code:** `stockanalyzer/brokers/`, how-to in `docs/brokers.md`

## Context

The app runs strategy bots on a virtual book. The next step is real execution
for a user in Israel, starting with about $1,000, trading US stocks and US
leveraged ETFs (SNXX, NBIZ, SOXL…) from the radar worker on the NUC.

What mattered, in order:
1. The broker accepts Israeli residents and lets them trade US leveraged ETFs.
2. A Python API that runs unattended in Docker, with a free paper account.
3. Low cost at small size ($300 orders, ~$1,000 account), including moving money.
4. Easy to replace later without touching bot code.

## Decision

1. **Broker: Interactive Brokers, IBKR Pro, direct account, Tiered pricing,
   cash account.** API: TWS API through IB Gateway (`gnzsnz/ib-gateway` image),
   client library `ib_async`.
2. **Alpaca is the second connector**, built now because it was simple, used on
   paper to prove that switching works. Live use only if Alpaca confirms it
   accepts Israeli residents.
3. **All broker access goes through `stockanalyzer.brokers.Broker`.** Switching
   broker is one setting: `BROKER=ibkr|alpaca|sim`. Nothing outside the package
   imports `ib_async` or `alpaca`.
4. **The virtual book stays the source of truth for judging the algorithm.** A
   router copies chosen bots' trades to the broker; real fills are a second
   record, used to measure slippage, never to re-score the algorithm.
5. **Safe by default:** paper unless `BROKER_MODE=live` *and*
   `BROKER_ALLOW_LIVE=1`; copying off unless `BROKER_TRADING_ENABLED=1` and the bot
   is listed in `BROKER_MIRROR_TRADERS`; $300 per-order cap; $30 daily loss limit;
   no entries outside regular hours.

## Why IBKR

- Clear acceptance of Israeli residents; shekel deposits to an Israeli bank account
  IBKR holds; conversion at about 0.002%. (IBKR Lite is not offered in Israel.)
- EU PRIIPs rules that block US ETFs for EU residents don't apply to Israelis.
- Same API for paper and live; mature Python library; brackets, stop changes,
  fills, positions.
- Cheapest real cost at $1,000: Tiered ≈ $0.80 per round trip on a $300 order
  (0.27%), against $2 on Fixed and $3 assumed today. Alpaca's $0 commission is
  cancelled by US-dollar wire fees (≈ $20–50 in, $50 out) at this account size.

## Alternatives rejected

| Option | Why not (now) |
|---|---|
| Alpaca as the primary | Israeli eligibility not confirmed; wire costs dominate at $1,000 |
| eToro public API | New and still changing in 2026; weak fit for brackets and stop changes |
| Israeli brokers (IBI, Meitav, Excellence) | No public retail trading API |
| IBKR via an Israeli reseller | Same API with an extra layer, possibly a different entity |
| IBKR Client Portal Web API / OAuth | OAuth is institutions-only; the portal gateway needs a browser login about daily |
| Saxo, TradeStation, Tradier | Higher cost or unclear eligibility |

## Consequences

- **Weekly manual step:** IB Gateway restarts daily without 2FA, but about once a
  week someone approves the login on IBKR Mobile. Until then the connector returns
  `BrokerUnavailable` and the router skips orders (`failed`, never an exception).
- **One Gateway per IBKR login.** Each user who trades live needs their own
  gateway container. Fine for 1–3 users.
- **Cash account, T+1.** Sale proceeds are usable the next business day. The router
  checks settled cash before every entry (IBKR reports `SettledCash`; Alpaca
  doesn't, so it falls back to cash).
- **Tax:** a foreign broker doesn't withhold Israeli capital-gains tax; users file
  yearly. A yearly realized P&L export is planned.
- **Algorithm rule:** wiring the router into the radar worker changes *how bots
  execute*, so it ships in its own `[ALGO]` PR (CLAUDE.md). The package itself
  changes no decision and nothing calls it yet.

## Revisit when

- Alpaca confirms Israeli accounts → consider it for users who want a no-gateway setup.
- IBKR opens OAuth to individual accounts → drop the Gateway container.
- The account grows past ~$25k or trades options → re-check Tiered vs Fixed and data fees.
- eToro's API stabilises (re-check in 2027).
