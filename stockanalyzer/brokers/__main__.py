"""Look at the configured broker, and complete this program's record of the account.

    python -m stockanalyzer.brokers check
    python -m stockanalyzer.brokers import-statement flex.xml
    python -m stockanalyzer.brokers record-cash --account U1 --at "2026-12-29 10:00" --usd 500 --note deposit
    python -m stockanalyzer.brokers release-order sa-<trade id> --account U1

``check`` prints health, account, positions, open orders and unfinished business for
``BROKER`` / ``BROKER_MODE``. The others write to the ledger in ``DATABASE_URL``. None of them
ever places, changes or cancels an order.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from . import BrokerError, BrokerSettings, get_broker


def check() -> int:
    try:
        broker = get_broker()
    except BrokerError as exc:
        print(f"config error: {exc}")
        return 2
    h = broker.health()
    print(f"broker   {h.broker} ({h.mode})")
    print(f"health   {'connected' if h.connected else 'NOT connected'} | {h.detail}")
    if not h.connected:
        return 1
    try:
        a = broker.account()
        settled = "n/a" if a.settled_cash is None else f"{a.settled_cash:,.2f}"
        print(f"account  {a.account_id} {a.currency}  cash {a.cash:,.2f}  settled {settled}  "
              f"buying power {a.buying_power:,.2f}  equity {a.equity:,.2f}")
        pos = broker.positions()
        print(f"positions ({len(pos)})")
        for p in pos:
            print(f"  {p.symbol:<8} {p.qty:>6} @ {p.avg_cost:,.4f}")
        orders = broker.open_orders()
        print(f"open orders ({len(orders)})")
        for o in orders:
            px = o.limit_price or o.stop_price or ""
            print(f"  {o.client_order_id:<24} {o.side:<4} {o.qty:>5} {o.symbol:<8} "
                  f"{o.type:<6} {px} {o.state.value}")
        if broker.name != "sim":
            _unfinished(f"{broker.name}/{a.mode}/{a.account_id}")
    except BrokerError as exc:
        print(f"error: {exc}")
        return 1
    finally:
        broker.close()
    return 0


def _unfinished(account: str) -> None:
    from . import ledger
    with ledger.account_lock(account) as book:
        if book.pending:
            print(f"unconfirmed order: {book.pending}")
        for rec in book.unfinished_exits():
            print(f"unfinished {rec['kind']}: {rec['symbol']} {rec['trade_id']} "
                  f"{rec['state']} {rec['detail']}")


def _key(account: str) -> str:
    settings = BrokerSettings.from_env()
    return f"{settings.broker}/{settings.mode}/{account}"


def import_statement(path: str) -> int:
    from . import ledger, statement
    found = statement.parse(Path(path).read_text(encoding="utf-8-sig"))
    with ledger.account_lock(_key(found.account)) as book:
        new = statement.load(book, found)
    print("new in the ledger: " + ", ".join(f"{n} {what}" for what, n in new.items()))
    return 0


def record_cash(account: str, at: str, usd: float, note: str) -> int:
    from . import ledger
    ts = pd.Timestamp(at, tz="America/New_York").timestamp()
    with ledger.account_lock(_key(account)) as book:
        new = ledger.record_cash(book, f"manual-{ts:.0f}-{usd}", ts, usd, note)
    print("recorded" if new else "already recorded")
    return 0


def release_order(order_id: str, account: str) -> int:
    """For an order the owner has checked never reached the broker."""
    from . import ledger
    with ledger.account_lock(_key(account)) as book:
        if book.pending != order_id:
            print(f"the unconfirmed order is {book.pending}, not {order_id}")
            return 1
        ledger.acknowledge(book, order_id)
    print("released")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m stockanalyzer.brokers")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="show the account, read-only")
    imp = sub.add_parser("import-statement", help="add an IBKR Flex Query (XML) to the ledger")
    imp.add_argument("file")
    cash = sub.add_parser("record-cash", help="explain a deposit, interest, fee or exchange")
    cash.add_argument("--account", required=True)
    cash.add_argument("--at", required=True, help="New York time")
    cash.add_argument("--usd", required=True, type=float)
    cash.add_argument("--note", default="")
    free = sub.add_parser("release-order", help="an order you checked never reached the broker")
    free.add_argument("order_id")
    free.add_argument("--account", required=True)
    a = ap.parse_args(argv)
    if a.command == "import-statement":
        return import_statement(a.file)
    if a.command == "record-cash":
        return record_cash(a.account, a.at, a.usd, a.note)
    if a.command == "release-order":
        return release_order(a.order_id, a.account)
    return check()


if __name__ == "__main__":
    sys.exit(main())
