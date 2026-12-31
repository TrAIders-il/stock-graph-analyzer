"""Read an IBKR Activity Flex Query (XML) into the account's ledger.

IB Gateway only lists today's executions, so a day this program was offline is missing from
the ledger for good. The owner downloads a Flex Query for those days and imports it here
(``python -m stockanalyzer.brokers import-statement FILE``). It fills in executions and
commissions, applies corrections and splits, and records cash that moved without a trade.
Importing the same file twice changes nothing.

The query needs the sections Trades (level of detail: execution), Cash Transactions and
Corporate Actions. Written from IBKR's field list; no real statement has been imported yet.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace

import pandas as pd

from . import ledger
from .base import Fill

_WHEN = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})(?:[;, T]+(\d{2}):?(\d{2}):?(\d{2}))?")
_SPLIT = re.compile(r"SPLIT\s+(\d+)\s+FOR\s+(\d+)", re.I)


@dataclass
class Statement:
    account: str
    fills: list[Fill] = field(default_factory=list)
    splits: list[dict] = field(default_factory=list)      # record_split arguments
    cash: list[dict] = field(default_factory=list)        # record_cash arguments


def _ts(text: str) -> float:
    """Statement times are New York times, written with or without separators."""
    found = _WHEN.search(text or "")
    if not found:
        raise ValueError(f"unreadable statement time {text!r}")
    y, m, d, *clock = (int(x or 0) for x in found.groups())
    return pd.Timestamp(y, m, d, *clock, tz="America/New_York").timestamp()


def parse(text: str) -> Statement:
    root = ET.fromstring(text)
    reports = root.findall(".//FlexStatement")
    if len(reports) != 1:
        raise ValueError(f"expected one account in the statement, found {len(reports)}")
    report = reports[0]
    out = Statement(account=report.get("accountId") or "")
    if not out.account:
        raise ValueError("the statement names no account")
    for row in report.iter("Trade"):
        if row.get("levelOfDetail", "EXECUTION").upper() != "EXECUTION":
            continue                                        # order and symbol totals repeat them
        if row.get("assetCategory", "STK") == "CASH":
            _exchange(row, out)
            continue
        if row.get("assetCategory", "STK") != "STK" or row.get("currency") != "USD":
            raise ValueError(f"unsupported trade in {row.get('symbol')}: only US stocks and ETFs")
        if row.get("ibCommissionCurrency", "USD") != "USD":
            raise ValueError("commission currency requires reconciliation")
        qty = abs(float(row.get("quantity")))
        out.fills.append(Fill(
            client_order_id=row.get("orderReference") or f"statement-{row.get('ibOrderID')}",
            symbol=row.get("symbol"), side="buy" if row.get("buySell", "").startswith("BUY") else "sell",
            qty=int(qty) if qty.is_integer() else qty, price=float(row.get("tradePrice")),
            commission=-float(row.get("ibCommission") or 0), ts=_ts(row.get("dateTime")),
            execution_id=row.get("ibExecID") or ""))
    for row in report.iter("CashTransaction"):
        if row.get("currency") == "USD" and row.get("levelOfDetail", "DETAIL").upper() == "DETAIL":
            out.cash.append(dict(event_id=f"cash-{row.get('transactionID')}", ts=_ts(row.get("dateTime")),
                                 amount=float(row.get("amount")), note=row.get("type") or ""))
    for row in report.iter("CorporateAction"):
        note = row.get("actionDescription") or row.get("description") or ""
        split = _SPLIT.search(note)
        if split:
            out.splits.append(dict(event_id=f"split-{row.get('transactionID')}", symbol=row.get("symbol"),
                                   ts=_ts(row.get("dateTime")), ratio=int(split[1]) / int(split[2]),
                                   note=note))
    return out


def _exchange(row, out: Statement) -> None:
    """A currency exchange moves USD without touching a share."""
    qty, symbol = float(row.get("quantity")), row.get("symbol") or ""
    if row.get("currency") == "USD":
        amount = float(row.get("proceeds"))
    elif symbol.startswith("USD."):
        amount = qty
    else:
        return
    if row.get("ibCommissionCurrency") == "USD":
        amount += float(row.get("ibCommission") or 0)
    out.cash.append(dict(event_id=f"fx-{row.get('ibExecID')}", ts=_ts(row.get("dateTime")),
                         amount=amount, note=f"exchange {symbol}"))


def load(book, found: Statement) -> dict[str, int]:
    """Write a statement into the locked ledger. Returns how much was new."""
    before = {row["execution_id"]: row for row in book.executions()}
    fills = []
    for fill in found.fills:
        old = before.get(fill.execution_id)
        if old:                      # the live report has the exact second and our own order id
            fill = replace(fill, ts=old["ts"], client_order_id=old["client_order_id"])
            if old["commission"] is not None and abs(old["commission"] - fill.commission) < 0.005:
                fill = replace(fill, commission=old["commission"])
        fills.append(fill)
    ledger.store(book, fills)
    return {"executions": len({r["execution_id"] for r in book.executions()} - set(before)),
            "splits": sum(ledger.record_split(book, **s) for s in found.splits),
            "cash": sum(ledger.record_cash(book, **c) for c in found.cash if c["amount"])}
