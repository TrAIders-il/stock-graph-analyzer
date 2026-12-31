# Brokers

Real (or paper) order execution, behind one interface. Why IBKR first:
`docs/decisions/2026-11-29-broker-choice.md`.

## What's there

```
stockanalyzer/brokers/
  base.py      Broker protocol, OrderRequest / BracketRequest, OrderStatus, Fill, errors
  config.py    BrokerSettings (which broker) and RouterSettings (limits), from env
  sim.py       SimBroker: in-memory, for tests, replays and dry runs
  ibkr.py      IBKRBroker: ib_async → IB Gateway
  alpaca.py    AlpacaBroker: alpaca-py → Alpaca REST
  router.py    copies virtual-book trades to the broker (not wired in yet)
  ledger.py    what really filled at an account, and its one unconfirmed order
  poller.py    worker thread: checks each saved account, read-only, for the page
  __main__.py  python -m stockanalyzer.brokers check
compose.broker.yaml   IB Gateway container + broker env for the worker
```

**Status:** the interface, both connectors and the router are built and tested
against stand-ins for the two libraries. Nothing in the app calls them yet.
Connecting the router to the radar worker is the next step, as an `[ALGO]` PR.

## The Broker page

Top right, **🏦 Broker**. Each user connects one account and picks the bots that may
trade on it.

- **Connection:** IBKR, paper or live (live only for admins, and only when the server
  sets `BROKER_ALLOW_LIVE=1`), the IBKR account id (optional), and under *Advanced*
  where IB Gateway listens. Empty host / port / client id use the server's `IBKR_HOST`,
  `IBKR_PORT`, `IBKR_CLIENT_ID`, so the same saved account works on the desktop
  (`127.0.0.1:4002`) and in Docker (`ib-gateway:4004`). No password is stored: IB Gateway
  holds the login.
- **Status:** the radar worker checks each saved account every 60 s, and within ~5 s of
  **Save** or **🔄 Check now**, and writes what it saw to `broker_status`: connected or
  not (with what to do about it), cash, settled cash, buying power, equity, positions and
  open orders. The page reads that row; the app itself never connects to the broker
  (in Docker it can't: only `radar-worker` is on the `broker` network).
- **Bots:** linked bots, max order $ and daily loss $ (at most the server's
  `BROKER_MAX_ORDER_USD` / `BROKER_DAILY_LOSS_LIMIT_USD`), and the copy switch. Copying
  also needs the server kill switch `BROKER_TRADING_ENABLED=1`
  (`RouterSettings.from_account`). **Order sending is not wired in yet**: it comes as a
  separate `[ALGO]` PR; until then the page only saves the choice.

Code: `stockanalyzer/ui/broker.py` (page), `stockanalyzer/brokeraccounts.py` (validation,
per-user API), `db/repositories/broker_accounts.py`, `brokers/poller.py` (worker thread,
started in `radar_worker.main` beside the radar loop).

## The interface

```python
from stockanalyzer.brokers import get_broker, BracketRequest

broker = get_broker()                       # from BROKER / BROKER_MODE
broker.health()                             # Health(connected=..., detail=...)
broker.place_bracket(BracketRequest("sa-ab12", "SNXX", qty=10,
                                    stop_price=29.0, target_price=32.0))
broker.modify_stop("sa-ab12-stop", 29.6)
broker.cancel("sa-ab12-target")
broker.get_order("sa-ab12")                 # OrderStatus | None
```

Rules every connector follows:
- Orders are addressed by **our** `client_order_id`. Placing the same id twice
  returns the existing order instead of sending a second one. Bracket legs are
  `<id>-stop` and `<id>-target`.
- Prices are rounded to the tick inside the connector ($0.01, or $0.0001 below $1).
- Whole shares only.
- Connectors execute or raise. Sizing, gates and limits live in the router and bots.
- Errors: `BrokerUnavailable` (retry later: gateway down, weekly login pending),
  `OrderRejected` (don't retry), `BrokerConfigError` (fix settings), `OrderNotFound`.

## Switching broker

Change `BROKER` in `.env` and restart the worker:

| `BROKER` | Needs | Paper / live |
|---|---|---|
| `sim` (default) | nothing | in-memory |
| `ibkr` | IB Gateway running and logged in | the Gateway's `TRADING_MODE` + `BROKER_MODE` |
| `alpaca` | `ALPACA_API_KEY`, `ALPACA_SECRET_KEY` | paper keys with `BROKER_MODE=paper` |

Live needs both `BROKER_MODE=live` and `BROKER_ALLOW_LIVE=1`; otherwise settings
refuse to load.

## Router settings (all off by default)

| Variable | Default | Meaning |
|---|---|---|
| `BROKER_TRADING_ENABLED` | `0` | master switch for copying trades |
| `BROKER_MIRROR_TRADERS` | empty | comma list of bots to copy, e.g. `bot-gap-go` |
| `BROKER_MAX_ORDER_USD` | `300` | order size cap; size = whole shares of `min(stake, cap)` |
| `BROKER_DAILY_LOSS_LIMIT_USD` | `30` | no new entries once today's closed round trips lost this much |
| `BROKER_ALLOW_OUTSIDE_RTH` | `0` | allow entries outside 09:30–16:00 ET |
| `BROKER_GAP_STRESS_PCT` | `0` | when the loss limit is checked, assume every stop fills this many percent lower |

The router also refuses an entry it can't pay for with settled cash, and never
raises: every call returns a `RouteResult` (`placed`, `modified`, `closed`,
`skipped`, `failed` or `emergency`, with a reason).

**The daily loss limit** counts today's closed sales, the open loss, and what every held share
would still lose at its stop, each once. A gain on one position never pays for the risk of
another. A share held overnight is measured from the previous close, which the caller supplies
(`Router(prev_close=...)`). Without it, or without a current price, no entry is placed.

Create it with the account's owner: `Router(broker, settings, user_id=...)`. The owner's ETF
links say which held funds share a stock. Without an owner it adds nothing while anything is held,
and neither does a ticker nobody could classify yet.

## The router's ledger

Two tables, written through `db/repositories/broker_ledger.py`: `broker_executions` holds every
fill the broker reported, once, and `broker_ledgers` holds one row per account with the order that
is not confirmed yet. That row is also the lock: two clients never decide on one account together.

Before each entry the router compares the broker's fills with its positions. It places nothing when:

- they disagree, or the broker changed a fill it had already reported. A commission that arrives
  after its fill is not a change; until it arrives the fill counts as costing $2.50. A reported
  zero is a confirmed zero: another amount after it is a change. When the statement shows that the
  new amount is right, a person replaces it with `ledger.correct_commission`. That call checks the
  shares first, keeps the old amount, the new one and the reason in `broker_events`, and does
  nothing the second time. There is no command for it yet.
- the last order is unconfirmed. This happens when the connection drops between sending an order
  and seeing it at the broker. The router clears it by itself once the broker shows the order,
  with its stop if it filled.
- the trade's quote is more than 60 seconds old or has no time (`snapshot.quote_ts`). A price
  built from 5-minute bars is usually older than that, so those trades are refused.

**An order the broker never shows** keeps the account blocked on purpose. A person checks the
broker's own order list for its id (`python -m stockanalyzer.brokers check` prints it). If the order
is not there, `release-order <id> --account <account>` clears it. If it is there but the router
does not see it, that is a connector fault: leave the row and fix the connector.

### Selling

A sale has to take the protective stop away first, so a failure in the middle could leave shares
with no stop. Every exit and stop move is therefore written to `broker_exits` before anything is
cancelled, and ends in one of these:

| Result | Meaning |
|---|---|
| `closed` / `modified` | Done. Repeating the call sends nothing |
| `placed` | The sale is waiting for fills |
| `failed` | The sale did not go through. A stop at the broker still protects the shares |
| `emergency` | Shares may be held without a stop. It is logged as critical and blocks new entries |

**Whoever connects the router must call `Router.recover()` at start and on every cycle.** It
finishes what was interrupted. With trading switched off it sends nothing and only reports.

**An order the broker does not list proves nothing.** IBKR lists finished orders of the current day
only, so the entry of a share held overnight is not listed the next morning. The router then reads
the purchase from the executions, the broker's and its own ledger's, and still compares the shares
left with the position before it sells. `recover()` stores the day's executions on every cycle for
that reason. Without a recorded purchase the operation is an emergency until reconciliation. An
emergency blocks new orders but cannot guarantee that the broker has a working stop.

- An exit is recorded before the first question to the broker (`asked`), so one that arrives while
  the connection is down is still done later. If the connection was never up, the account is unknown
  and nothing can be recorded: the caller must repeat a `failed` exit.
- A stop that is no longer listed after its cancel may still work. Nothing is sold in that cycle, nor
  while any sell order for the ticker works that this trade does not know.

### Completing the record from a statement

IB Gateway lists only today's executions, so a day this program was offline is missing.

```powershell
python -m stockanalyzer.brokers import-statement flex.xml
```

It reads an IBKR Activity Flex Query (Trades at execution level, Cash Transactions, Corporate
Actions), adds missing fills and commissions, applies corrections and splits, and records cash that
moved without a trade. The same file twice changes nothing. `record-cash` adds a deposit or
withdrawal by hand. The router then compares positions, open orders and cash with its record, and
places nothing while they disagree.

## Local setup (Windows desktop, paper)

1. Install the libraries: `.venv/Scripts/python.exe -m pip install ".[brokers]"`.
2. Install IB Gateway from IBKR, log in with the **paper** username, and in
   Configure → Settings → API → Settings: enable "ActiveX and Socket Clients",
   untick "Read-Only API", port 4002, allow 127.0.0.1.
3. Check it:

```
BROKER=ibkr BROKER_MODE=paper .venv/Scripts/python.exe -m stockanalyzer.brokers check
```

## NUC setup (Docker, paper)

1. Put the IBKR **paper** username in `.env` as `IBKR_USERNAME` and the password in
   `secrets/ibkr_password.txt` (the folder is git-ignored; `chmod 600` the file).
2. Set `BROKER=ibkr` and `BROKER_MODE=paper` in `.env`.
3. Start with the overlay. It also builds the image with the broker libraries:

```bash
docker compose -f compose.yaml -f compose.broker.yaml up -d --build
docker compose -f compose.yaml -f compose.broker.yaml exec radar-worker \
  python -m stockanalyzer.brokers check
```

4. Approve the login on IBKR Mobile when it asks (first start, then about weekly).

The gateway publishes no ports; only containers on the internal `broker` network
reach its API (paper 4004, live 4003).

**Pinning:** after the first pull, replace `ghcr.io/gnzsnz/ib-gateway:stable` in
`compose.broker.yaml` with the digest from
`docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/gnzsnz/ib-gateway:stable`.

## Adding another broker

1. New file `stockanalyzer/brokers/<name>.py` with a class implementing every
   method of `Broker`. Import the broker's library lazily, inside the class, and
   raise `BrokerConfigError` with an install hint when it's missing.
2. Map their order states to `OrderState`, and their errors to the four error types.
3. Make `place` / `place_bracket` idempotent on `client_order_id`.
4. Add the name to `BROKERS` in `config.py` and a branch in `get_broker`.
5. Tests with a stand-in client, like `tests/test_broker_adapters.py`.

## Known limits

- IBKR: finding an order after a reconnect relies on `reqCompletedOrders`; check on
  paper that a restart in the middle of a trade still finds the bracket legs.
- Alpaca: confirm on paper that `get_order_by_client_id` returns a bracket's legs,
  and that a replaced stop leg shows up in the parent's legs.
- SimBroker keeps its state in memory only.
- A reverse split that leaves a fraction of a share needs a person: the router stops at the mismatch.

## To verify on a paper account

Nothing below has run against a real broker. Do it before any funded trial.

1. Entry, stop and target of one IBKR bracket are linked: one leg filling cancels the other.
2. A restart in the middle of a trade still finds all three orders.
3. A sale refused after the stop was cancelled gets a new stop (`failed`, not `emergency`).
4. `modify_stop` answers with the new stop price, not the old one.
5. The commissions reported match `costs.order_fee`, also for a partly filled order.
6. A real Flex statement imports, and `check` reports no difference afterwards.
7. Hide an entry during exit recovery. Verify the alert and blocked entries, then reconcile
   broker positions and executions before resuming.
8. Hold a share overnight, restart the gateway, and close it the next day. Check which orders and
   executions IBKR still lists.
