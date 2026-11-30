# Broker integration — choice for Israel + a switchable broker interface

Date: 2026-11-29. Status: **phase 1 built; IBKR and Alpaca connectors, router and
Gateway overlay built but not wired into the worker.** Decision record:
`docs/decisions/2026-11-29-broker-choice.md`; how-to: `docs/brokers.md`.
Differences from §3 below: settings come from env (no `broker_accounts` /
`broker_orders` tables yet; trades are linked by the `sa-<trade id>` order-id
convention), and the protocol uses our `client_order_id` everywhere instead of
broker order ids.

## 1. Recommendation

**Primary: Interactive Brokers (IBKR Pro, direct account).** Build the app against
a broker-neutral interface (§3) with IBKR as the first real adapter. Alpaca is the
second adapter if it confirms Israeli eligibility.

Why IBKR wins for this app:

| Need | IBKR | Comment |
|---|---|---|
| Accepts Israeli residents | ✅ Clear, long-standing | ILS deposits go to an Israeli bank account IBKR holds; you convert in-account. IBKR **Lite is not available to Israeli residents**, so it is IBKR Pro. |
| Trades what our bots trade (US leveraged / inverse ETFs: SNXX, NBIZ, SOXL…) | ✅ likely | EU PRIIPs/KID blocks don't apply to Israeli residents (non-EEA). **Verify** after opening that a test order for SNXX is accepted. |
| Free paper account with the same API | ✅ | Paper and live use the same code path, only the login differs. |
| Python API | ✅ TWS API via `ib_async` (maintained successor of `ib_insync`) | Mature: brackets, OCA, stop modify, fills, positions, PnL, streaming. |
| Runs on the NUC in Docker | ✅ with one caveat | `gnzsnz/ib-gateway` image (IB Gateway + IBC + Xvfb). Daily auto-restart needs no 2FA; **about once a week a human approves 2FA** on the IBKR mobile app. |
| Cost per round trip | ≈ $2 (Fixed: $0.005/share, $1 min per side) | Today `costs.ACCOUNT_FEE` assumes $3 ($1.50 + $1.50). |
| Day-trading rule | ✅ PDT $25k rule replaced | SEC approved FINRA's intraday-margin replacement (Apr 2026, effective Jun 4 2026, phased to Oct 2027). Check what IBKR applies to your account. |

The weak points of IBKR, in our context:
- **Weekly 2FA login** for the Gateway — the only manual step. We surface it in the
  sidebar (like the worker status) and Telegram/desktop-notify when it is needed.
- **Client Portal Web API / OAuth are not a good fit for individuals**: OAuth 2.0 is
  for institutions only; the CP Gateway needs a browser login about daily. Use the
  TWS API through IB Gateway.
- **Real-time market data via API needs a subscription** (US bundle, a few $/month,
  partly waived by commissions — check the current price on your account). We keep
  Finnhub/Twelve Data for analysis; the broker quote is only an execution sanity check.
- One Gateway = one IBKR login. Each app user who trades live needs their own
  Gateway container (fine for 1–3 users on the NUC).

### Alternatives considered

| Broker | Israel | API | Verdict |
|---|---|---|---|
| **Alpaca** | ❓ Not confirmed. Country list is "ask support"; non-US funding is USD wire only. | Best developer experience: API keys, REST + websocket, no Gateway, no weekly login, free paper for anyone. | **Second adapter.** Use Alpaca *paper* right away to prove the interface works with two brokers; go live only if support confirms Israel. |
| **eToro** (Israeli company) | ✅ | Public API since late 2025, "select users", verified account required, endpoints still changing in 2026 (orders consolidated May 2026). | Not now: young API, CFD-style positions, poor fit for bracket/stop management. Re-check in 2027. |
| **Israeli brokers** (IBI Trade, Meitav Trade, Excellence, banks) | ✅ Native, Hebrew, **tax withheld at source** | No public retail trading API. | Not possible for automation. |
| **Interactive Israel / IBI Smart-style introducers** | ✅ | They resell IBKR (e.g. inter-il.com → IB Ireland, CySEC, not ISA-regulated). | Same API as IBKR, but extra layer and possibly the Irish entity. Prefer a direct IBKR account. |
| **Saxo** (OpenAPI, OAuth) | ✅ probably | Clean REST + OAuth. | Higher costs on US stocks; good candidate for a 3rd adapter. |
| **TradeStation / Tradier** | ❓ conflicting sources | Good REST APIs. | Verify eligibility first; not worth the time now. |
| **Schwab Trader API** | ❌ US accounts only (to verify) | — | Skip. |

### What "easy for Israeli customers" also means: tax
A foreign broker (IBKR, Alpaca) **does not withhold Israeli capital-gains tax**
(25%); the customer files an annual report. Israeli brokers withhold at source.
US dividends are withheld at the US–Israel treaty rate after the W-8BEN. The app
should export a yearly realized-P&L report per user (we already have
`scripts/export_trades.py` to build on). Not tax advice — the user should confirm
with an accountant.

## 1b. Starting small — a $1,000 account

**Verdict: IBKR still wins at $1,000, on the *Tiered* plan, in a *cash* account.**

### One-time and monthly costs
| | IBKR Pro | Alpaca (if it accepts Israel) | eToro |
|---|---|---|---|
| Minimum deposit | $0 | $0 | Unclear for Israel (one guide says $10,000, others $50–200) |
| Deposit from Israel | ILS local transfer to IBKR's Israeli bank account (cheap) | USD SWIFT wire only — your bank's outgoing fee, typically tens of $ | Card / transfer; ILS conversion reported ~1.5% each way |
| ILS → USD | ~0.002%, $2 minimum per conversion | Done by your bank before the wire | ~1.5% (unverified) |
| Withdrawal | First per month free | $50 international wire (forum figure) | $5, $30 minimum |
| Inactivity / account fee | None | None | Sources conflict |
| Real-time data for the API | Check what's free on the account; the paid US bundle is a few $/month | Free IEX feed | — |

On $1,000, one Alpaca round trip of wires (≈ $20–50 in + $50 out) costs **5–10% of
the account**. That cancels its $0 commission unless you never move money.

### Commission drag per trade (round trip)
| Fee | $300 stake | $500 | $1,000 | 40 trades/month on a $1,000 account |
|---|---|---|---|---|
| Today's assumption ($1.50 + $1.50) | 1.00% | 0.60% | 0.30% | $120 = 12%/month |
| IBKR **Fixed** ($1 min per side) | 0.67% | 0.40% | 0.20% | $80 = 8%/month |
| IBKR **Tiered** ($0.35 min + exchange/clearing ≈ $0.40 per side) | **0.27%** | **0.16%** | **0.08%** | **$32 = 3.2%/month** |
| Alpaca ($0) | 0% | 0% | 0% | $0 (wire costs above) |

For small orders Tiered is about 2.5× cheaper than Fixed: the $0.35 minimum is what
you pay on 15–50 shares. Exchange fees vary by venue, so measure the real number from
the first fills (`broker_orders.commission`) and only then update `costs.ACCOUNT_FEE`.
`costs.breakeven_stake` then shows which setups still make money at $300.

### Rules that matter at $1,000
- **Cash account, not margin.** US margin accounts need $2,000 equity, so at $1,000
  it's a cash account anyway. The PDT rule doesn't apply to cash accounts.
- **T+1 settlement.** In a cash account the proceeds of a sale settle the next
  business day. Re-buying with unsettled money and selling again the same day is a
  good-faith violation, and repeats get the account restricted. In practice, $1,000
  supports about **$1,000 of new buys per day** (e.g. 3 × $300). The router must
  track settled cash and refuse an order it can't pay with settled funds — the
  virtual book doesn't model this today.
- **Whole shares.** On a $30 ETF a $300 stake is 10 shares; rounding down loses up
  to one share of size. Fractional shares exist at IBKR, but not for every
  order type and not through every API path, so the interface stays whole-share.
- **Size caps.** `BROKER_MAX_ORDER_USD=300` and a daily-loss limit of e.g. $30 (3%)
  for the first live month.

## 2. Your account setup (manual, once)

1. Open IBKR Pro at interactivebrokers.com (Israel as residence). Note which
   entity the application assigns (IB LLC or IB Ireland).
2. Trading permissions: US stocks/ETFs; complex/leveraged ETF permission if asked.
   Margin vs cash: **cash** (required below $2,000 anyway; no margin calls).
   Pricing plan: switch from Fixed to **Tiered** (Settings → Account Settings →
   Pricing / Commission Plan).
3. W-8BEN, fund with ILS to IBKR's Israeli account, convert to USD.
4. Enable the **paper trading account** (Settings → Paper Trading Account); it gets
   its own username.
5. Install IBKR Mobile for 2FA (IB Key).
6. Check: place one tiny SNXX limit order in paper and in live by hand.
7. Market data: subscribe the US bundle only if we decide the API quote is needed.

## 3. Broker interface (design)

New package `stockanalyzer/brokers/`, same shape as `data/providers.py`
(`BaseProvider` + `get_provider`):

```
stockanalyzer/brokers/
  __init__.py      get_broker(user_id) -> Broker   (registry, reads broker_accounts)
  base.py          Broker protocol, dataclasses, errors
  sim.py           SimBroker — in-memory fills; tests + replay
  ibkr.py          IBKRBroker — ib_async → IB Gateway (host/port/client_id)
  alpaca.py        AlpacaBroker — alpaca-py (phase 6)
  router.py        mirrors virtual-book trades to a broker (phase 3)
```

### Types (`base.py`)

```python
Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit", "stop", "stop_limit"]
TIF = Literal["day", "gtc"]

@dataclass(frozen=True)
class OrderRequest:
    client_order_id: str        # idempotency key = virtualbook trade id + leg
    symbol: str
    side: Side
    qty: int                    # whole shares (fractional not portable)
    type: OrderType
    limit_price: float | None = None
    stop_price: float | None = None
    tif: TIF = "day"
    outside_rth: bool = False

@dataclass(frozen=True)
class BracketRequest:          # entry + stop + target, OCA-linked exits
    entry: OrderRequest
    stop_price: float
    target_price: float

@dataclass(frozen=True)
class OrderStatus:  broker_order_id, client_order_id, status, filled_qty, avg_fill_price, ts
@dataclass(frozen=True)
class Fill:         broker_order_id, symbol, side, qty, price, commission, ts
@dataclass(frozen=True)
class Position:     symbol, qty, avg_cost, market_value
@dataclass(frozen=True)
class Account:      account_id, currency, cash, buying_power, equity, mode  # paper|live
@dataclass(frozen=True)
class Health:       connected: bool, authenticated: bool, needs_login: bool, detail: str

class BrokerError(RuntimeError): ...
class BrokerUnavailable(BrokerError): ...   # gateway down / not logged in → retry later
class OrderRejected(BrokerError): ...       # broker said no → don't retry
```

### Protocol

```python
class Broker(Protocol):
    name: str
    mode: Literal["paper", "live"]

    def health(self) -> Health: ...
    def account(self) -> Account: ...
    def positions(self) -> list[Position]: ...
    def open_orders(self) -> list[OrderStatus]: ...
    def place(self, req: OrderRequest) -> OrderStatus: ...
    def place_bracket(self, req: BracketRequest) -> list[OrderStatus]: ...
    def modify_stop(self, broker_order_id: str, new_stop: float) -> OrderStatus: ...
    def cancel(self, broker_order_id: str) -> None: ...
    def fills(self, since_ts: float) -> list[Fill]: ...
    def close_position(self, symbol: str, client_order_id: str) -> OrderStatus: ...
```

Rules every adapter must follow (checked by one shared contract test suite run
against `SimBroker` and, with a flag, against the real paper accounts):
- `place*` is **idempotent on `client_order_id`**: a retry after a timeout never
  creates a second order (IBKR: `orderRef`; Alpaca: `client_order_id`).
- Prices are rounded to the instrument tick inside the adapter, never by callers.
- Adapters never decide anything: no sizing, no gating — they execute or raise.
- No SQLite-specific code; persistence stays in `db/repositories/`.

### Persistence (Alembic revision + models)

- `broker_accounts`: `user_id`, `broker` (`ibkr|alpaca|sim`), `mode` (`paper|live`),
  `enabled`, `config` JSON (host/port/client_id, account id — **no secrets**).
  Secrets (Alpaca keys, IBKR login for the Gateway) live in Docker secrets / env
  on the NUC, never in the DB or the repo.
- `broker_orders`: `user_id`, `trade_id` (FK to the virtual-book trade), `leg`
  (`entry|stop|target|exit`), `client_order_id` (unique), `broker_order_id`,
  `status`, `qty`, `requested_price`, `avg_fill_price`, `commission`, timestamps.
  This is what lets us measure **virtual vs real slippage** per bot.

### How it plugs in

The virtual book stays the **source of truth for algorithm measurement**
(`algorithm_correctness`, `stats` unchanged). A `router` mirrors chosen trades:

```
radar_worker → virtualbook.open_position(...)  → router.on_open(trade)  → broker.place_bracket
             → virtualbook.manage(...)         → router.on_stop_moved   → broker.modify_stop
             → virtualbook.mark/close(...)     → router.on_close        → broker.close_position
worker loop  → router.reconcile()  (every N s + on start): broker fills/positions → broker_orders
```

- Opt-in per trader: `BROKER_MIRROR_TRADERS=bot-gap-go` (default empty → no
  orders). Manual "me" trades get a Buy/Sell button with a confirm dialog.
- Sizing: `qty = floor(stake / entry)` with the stake from the book; a per-user
  cap (`BROKER_MAX_ORDER_USD`, default $300) wins.
- Kill switches: `BROKER_TRADING_ENABLED=0` by default; live needs
  `mode=live` in `broker_accounts` **and** the env flag. Daily loss limit and max
  open positions per user; when hit, the router stops opening and says so.
- Broker failures never break the virtual book: router errors are logged and
  shown, the virtual trade still exists.
- No entries from the router outside RTH, and none <45 min before the time stop
  (same as the live-signal rules).
- UI: sidebar shows broker health next to the worker status ("IBKR paper:
  connected" / "needs weekly login").

### Switching brokers later
Change one row in `broker_accounts` (or `BROKER=alpaca`); nothing above the
`Broker` protocol imports `ib_async` or `alpaca`. Adapter-specific libraries go
in an optional requirements group so the app runs without them.

## 4. Phases and PRs

| # | Work | PR type | Done when |
|---|---|---|---|
| 0 | Open IBKR account + paper (§2); confirm entity, SNXX permission, PDT status | manual | Paper order for SNXX filled by hand |
| 1 | `brokers/base.py`, `sim.py`, registry, contract tests | non-ALGO (nothing calls it) | `pytest` green |
| 2 | `ibkr.py` + `ib-gateway` service in docker-compose (paper), health in sidebar, read-only account/positions view | non-ALGO | NUC shows paper account balance; survives the daily restart |
| 3 | `broker_accounts` / `broker_orders` migration, `router.py`, reconcile, mirror **one bot to paper** | **[ALGO]** — it changes *how bots execute*; run `algo-gate`, expect no change in virtual results | 2 weeks of paper fills; slippage report virtual vs paper per bot |
| 4 | Manual Buy/Sell for "me" through the broker, with confirm | non-ALGO | Order round-trips in paper from the UI |
| 5 | Live: one bot, $300 cap, daily loss limit | **[ALGO]** | User approves; first week reviewed trade by trade |
| 6 | `alpaca.py` (paper) — proves switching works | non-ALGO | Contract tests pass on both adapters |
| 7 | Yearly realized-P&L export per user for Israeli tax filing | non-ALGO | CSV per tax year |

`costs.ACCOUNT_FEE` → IBKR's real commission is a measurement change; do it in its
own small PR once real fills give the number.

## 5. Open questions for the owner

1. Will other app users (e.g. shambik) trade their own IBKR accounts? That decides
   one Gateway container per user vs one for you only.
2. ~~Cash or margin account?~~ Cash, at $1,000 (see §1b).
3. Which bot is mirrored first? Suggest the one with the best idea-level record in
   `algorithm_correctness`, not the biggest raw count.

## Sources

- IBKR ETF page (IBKR Lite excludes Israel residence): https://www.interactivebrokers.com/en/trading/products-etfs.php
- IBKR OAuth 2.0 is for organizations only: https://www.interactivebrokers.com/docs/web-api/authentication/oauth-2/register
- IBKR forex restriction for Israeli retail clients: https://ibkrguides.com/kb/article-3242.htm
- IB Gateway Docker (IBC, headless): https://hub.docker.com/r/gnzsnz/ib-gateway
- Interactive Israel is an introducing broker to IB Ireland: https://www.inter-il.com/?p=3
- Alpaca country availability ("contact support"): https://alpaca.markets/support/countries-alpaca-is-available
- Alpaca non-US funding (USD only): https://alpaca.markets/support/international-use-fund-account
- eToro public API changelog: https://api-portal.etoro.com/changelog
- FINRA Regulatory Notice 26-10 (PDT replaced by intraday margin): https://www.finra.org/rules-guidance/notices/26-10
- Israel tax on IBKR investing (guide): https://www.olimaid.com/en/ibkr-tax-guide-israel
- IBKR US stock commissions (Tiered $0.0035/share, $0.35 min; Fixed $0.005, $1 min): https://www.interactivebrokers.com/support/faq/content/much-charge-us-stocks-28238472
- IBKR fee breakdown: https://brokerchooser.com/broker-reviews/interactive-brokers-review/interactive-brokers-fees
- Alpaca commissions: https://alpaca.markets/learn/trading-fees/
- Alpaca wire fees (forum): https://forum.alpaca.markets/t/pricing-and-fees/2309
- eToro fees: https://etoro.com/trading/fees
- BrokerChooser algo brokers in Israel: https://brokerchooser.com/best-brokers/best-brokers-for-algo-trading-in-israel
