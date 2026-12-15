"""Check the configured broker from a shell, read-only.

    python -m stockanalyzer.brokers check

Prints health, account, positions and open orders for ``BROKER`` /
``BROKER_MODE``. It never places, changes or cancels an order.
"""
from __future__ import annotations

import argparse
import sys

from . import BrokerError, get_broker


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
    except BrokerError as exc:
        print(f"error: {exc}")
        return 1
    finally:
        broker.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m stockanalyzer.brokers")
    ap.add_argument("command", choices=["check"])
    ap.parse_args(argv)
    return check()


if __name__ == "__main__":
    sys.exit(main())
