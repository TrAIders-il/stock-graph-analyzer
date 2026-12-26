# IBKR rollout: paper on staging, then real money on production

- **Date:** 2026-12-24
- **Status:** draft for review; nothing below is implemented yet
- **Read for this plan:** `CLAUDE.md`, `README.md`, `docs/brokers.md`,
  `docs/cloud-deployment.md`, `docs/bot-execution-rollback.md`,
  `docs/backup-restore.md`, the broker decision and integration plan,
  `algolab/BOT_RULES.md`, the guardrails and open hypotheses in
  `algolab/LEARNINGS.md`, the `project-map`, `nuc-ops` and `algo-gate` skills,
  and how those differ on `main`. Not every Markdown file was read.

## 1. Goal and decisions

| Topic | Decision |
|---|---|
| Money | Paper only now. Later a cash account, probably starting at $2,500 (user's figure for an Irish IBKR account; not verified). |
| Accounts | Code handles 5 users; run 1 or 2 now. |
| Environments | Staging (`devel`) and production (`main`) both run all the time and collect data. Broker testing is on staging. Real money comes with a `devel` to `main` merge. |
| Login | No stored passwords; test the real manual login (to confirm in phase 3). |
| Bots | Each user picks which and how many. |
| Limits | Paper testing: **$1,000 per order** (code default is $300), $30 daily loss, regular hours, copying off until switched on. Live limits: decide at go-live. |
| Alerts | Telegram. |
| Approvals | No second person; CI must pass. An `[ALGO]` PR still needs the owner's explicit approval before Claude merges it (`CLAUDE.md`). |

## 2. Findings that shape the work

1. **With a $300 order almost nothing would be copied.** The router applies the fee
   gate to the real order size: a $5 round trip, and at least $10 net at target.
   On $300 that needs a target **5% or more** away. The reversal bots aim at about
   3% (`BOT_RULES.md`). On the book's $1,000 the same gate needs only 1.5%. The $5
   fee is higher than the decision doc's IBKR Tiered estimate (about $0.80 on $300).
2. **Trades are opened and closed in two places:** the radar worker and the app
   (`app.py` `_run_bots` and others). The app cannot reach the gateway. Calling the
   router from the worker's bot paths would miss what the app does. The broker side
   must instead **follow the book in the database** (section 4).
3. **Not every bot is a day-trade bot.** The virtual book closes a bot's one-day
   trade at 15:58 ET. Swing bots (`bot-GO`, `bot-70`) hold up to about 3 days.
4. **A failed close can leave shares unprotected.** `Router.on_close` cancels the
   stop and target before selling, and a failure is not retried.
5. **A user can reach another user's account.** Host and port are free fields, and
   empty fields use the server's default gateway.
6. **Live mode is admin-only** (`live_allowed`). Real money for other users needs a
   decision and a code change.
7. **The cloud deploy has no broker support:** the overlay is not uploaded, the
   image lacks `ib_async`, `.env` has no broker settings.
8. **The compose overlay requires a stored username and password**, which
   conflicts with manual login.
9. **`main` lacks the Broker page**; it arrives with the merge.

Findings 4 and 5 come from reading the code; neither was reproduced by a run.

## 3. Target design

```
app (bots) ──┐
             ├──► database: virtual book (what should be held)
radar worker ┘                 │
                               ▼
              broker sync thread in radar-worker, per user
                 compares book with IBKR, places / moves / closes,
                 records every action, alerts on any difference
                               │  internal "broker" network
        ┌──────────────┬───────┴──────┬─────────────┐
   ib-gateway-1   ib-gateway-2   ...           ib-gateway-5
   (user A)       (user B)                     (compose profiles)
```

### Gateways
- `compose.broker.yaml`: five services `ib-gateway-1` to `-5` from one YAML anchor,
  each in its own profile (`gw1` to `gw5`), with its own login, memory limit and
  VNC port bound to `127.0.0.1`. No API port is published.
- `COMPOSE_PROFILES` decides how many run: `gw1` or `gw1,gw2` now.
- Unused slots must not require a username or password file (verify with
  `docker compose config`).
- Pin the image by digest, so a deploy does not pull a new one and force a login.

### Assignment
- Server setting `BROKER_GATEWAYS=gw1=ib-gateway-1:4004,gw2=ib-gateway-2:4004,...`.
- Alembic revision: `broker_accounts.gateway_slot`, unique, set by an admin only.
- Remove host, port and client id from the user form on the server.
- No slot means no connection. No default fallback. The local PC keeps its
  `127.0.0.1` setup.
- The account id reported by the gateway must equal the one assigned, or nothing
  is sent.

## 4. Broker sync (replaces calling the router from bot paths)

Every few seconds, for each user with copying on:
1. Read the open trades of the linked bots, and IBKR positions, orders and fills.
2. New open trade: place the bracket, only if it opened moments ago and the price is
   still near the entry. Never buy an old trade late.
3. Stop moved: move the stop.
4. Trade closed: close the position. If the sale fails, restore the stop, retry and
   alert.
5. Anything at IBKR that the book does not explain: alert, do not guess.
6. Store each action and result, and show them on the Broker page.

Rules: one thread owns the IBKR connections (or a client id different from the
status poller's); orders keep the `sa-<trade id>` ids, so repeating a step never
sends twice; two bots on one ticker are tracked per trade, though IBKR shows one
position.

## 5. Work plan

Each row is its own PR into `devel`, with tests and `python scripts/bump_version.py`.

| # | PR | `[ALGO]` | Contents | Done when |
|---|---|---|---|---|
| 0 | none | | Paper connection from the PC | Broker page shows "connected" |
| 1 | `fix/broker-isolation` | no | Gateway slots, admin assignment, migration | Test: user A cannot read user B |
| 2 | `feat/broker-gateways-cloud` | no | Five-slot overlay, image build with broker libraries (`image.yml`), deploy upload and `.env` (`deploy.yml`, `render_cloud_env.py`), `test_cloud_deployment.py` | Staging shows one gateway connected, read-only |
| 3 | part of 2 | | Login test without a stored password, over VNC through SSH; survives daily restart | A week with one manual login |
| 4 | `feat/telegram-alerts` | no | Disconnect, login due, worker stopped, plus an external uptime check | Stopping the gateway reaches the phone |
| 5 | `algo/broker-sync` | **yes** | Section 4, safe close, stop-all button, check of flat account after 15:58 | `SimBroker` tests: disconnect on entry, on exit, restart mid-trade |
| 6 | none | | Staging paper run, 1 account then 2 | Go-live criteria below |
| 7 | `devel` to `main` | | Production gateways, live settings | Owner's explicit approval |

PR 1 comes before anyone besides the owner connects an account.

For PR 5: `algo-gate`, a replay A/B, a dated `algolab/LEARNINGS.md` entry, and the
`## ⚠️ ALGORITHM CHANGE` section.

## 6. Server resources

Estimates, not measurements. Measure with `docker stats` first. About 1 GB per
gateway (`JAVA_HEAP_SIZE=768`).

Both environments must keep running, so the free allowance (2 OCPU, 12 GB) is
shared.

| Stage | Staging | Production | Cost |
|---|---|---|---|
| Today | 1 OCPU, 4 GB | 1 OCPU, 8 GB | free |
| 1–2 paper accounts on staging | 1 OCPU, 6 GB | 1 OCPU, 6 GB | free, if production fits in 6 GB (check first) |
| 1–2 live accounts on production | 1 OCPU, 4–6 GB | 1 OCPU, 6–8 GB | free, tight |
| 5 accounts | as needed | 2 OCPU, 12 GB | above the free allowance |

- Resize on a weekend after a backup; it interrupts data collection briefly.
- `infra/tofu` refuses plans above the free limits (`free_tier_limits`).
- Pay As You Go with a budget alert avoids idle reclaim; ask Oracle what is billed.

## 7. Weekly routine

- **Sunday** after 1:00 am US Eastern: each user logs in to their own gateway;
  check account, positions and orders.
- **Monday** before 9:30 am Eastern: check again.
- After any server reboot: log in again.

## 8. Go-live criteria

- 4–6 weeks of clean paper trading, including weekends and restarts.
- No position without a stop went unnoticed.
- Restart mid-trade recovered the stop and target.
- IBKR and the book agree on every trade, or the difference is explained.
- Fees and slippage measured; each live bot judged on the idea-level view.
- Each user has practised closing a position from IBKR Mobile.
- Legal check and written agreement for friends' real money.
- One successful test of the stop-all button.

## 9. What the owner does

- Install TWS, run the paper connection test.
- Enable paper accounts; give each gateway user its own IBKR login.
- Set up the Telegram bot (@BotFather) and put the token in GitHub secrets.
- Check production memory use; decide on paying before 5 accounts.
- Log in weekly. Approve the `[ALGO]` PR and the go-live.
- Ask an accountant about the Israeli tax report.

## 10. Open questions for team members

Please read the plan, then write your answer and name under each question. A
"suggested" answer is a starting point, not a decision.

**T1. Daily loss limit for paper testing: $30 or $100?**
The order size is $1,000. One stop 2.5% under the entry, plus the $5 fee, uses all
of $30 and blocks new entries for the day. Suggested: $100, to collect more data.
The server cap (`BROKER_DAILY_LOSS_LIMIT_USD`) is the most anyone can choose.

Answers:

- Michael: $100 for paper testing; $30 stops the day after one loss.

**T2. Which bots should trade first?**
Suggested: day-trade bots only, because swing bots can hold for about 3 days.

Answers:

- Michael: Day-trade bots only at first.

**T3. Login: are you fine logging in by hand every week, and after a server reboot?**
Planned: no passwords stored on the server. Your bots cannot trade until you log
in. The server's owner can technically reach a logged-in session.

Answers:

- Michael: Yes, weekly manual login is fine.

**T4. Do you want to trade real money later, or paper only?**
Live mode is admin-only today, so real money for others needs a code change, a
legal check and a written agreement.

Answers:

- Michael: Paper only for now; decide on real money after 4–6 clean weeks.

**T5. Are you willing to share the server cost?**
Up to 1 or 2 accounts may fit in the free allowance; 5 accounts needs paid
capacity. The price has not been checked yet.

Answers:

- Michael: Stay on the free allowance with 1–2 accounts, then check the price
  before adding more.

**T6. Do you agree with the go-live criteria in section 8?**
Anything to add or change?

Answers:

- Michael: Agreed. Please add one successful test of the stop-all button.
  Also: do account isolation (PR 1) before anyone else connects.

## 11. Open technical checks

- Do paper and live logins of one person work at the same time (staging paper,
  production live)? Verify with IBKR.
- Is IBC, the login tool in the gateway image, still maintained? A forum post says
  it was retired; unconfirmed. Check before PR 2.

The order size for paper testing is decided: $1,000. Set
`BROKER_MAX_ORDER_USD=1000` on the server (account values can only be lower) and
$1,000 on each Broker page.
