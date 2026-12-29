"""Broker executions and pending submissions. No inferred trades or synthetic fills."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .base import Fill


@contextmanager
def account_lock(path: Path):
    """Serialize reservations across local clients sharing the same journal."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS executions (account TEXT, id TEXT, data TEXT, "
                       "PRIMARY KEY(account,id))")
            db.execute("CREATE TABLE IF NOT EXISTS submissions (account TEXT, id TEXT, "
                       "PRIMARY KEY(account,id))")
            yield db
    finally:
        db.close()


def reconcile(db, key, incoming, positions):
    """Persist idempotent fills. Incomplete accounts cannot place new orders."""
    for fill in incoming:
        if not fill.execution_id:
            raise ValueError("missing execution identity")
        raw = json.dumps(asdict(fill), sort_keys=True, allow_nan=False)
        existing = db.execute("SELECT data FROM executions WHERE account=? AND id=?",
                              (key, fill.execution_id)).fetchone()
        if existing and existing[0] != raw:
            raise ValueError("broker correction requires reconciliation")
        db.execute("INSERT OR IGNORE INTO executions VALUES(?,?,?)", (key, fill.execution_id, raw))
    rows = db.execute("SELECT data FROM executions WHERE account=? ORDER BY rowid", (key,))
    fills = [Fill(**json.loads(data)) for data, in rows]
    shares = {}
    for fill in fills:
        shares[fill.symbol] = shares.get(fill.symbol, 0) + fill.qty * (1 if fill.side == "buy" else -1)
    if {s: n for s, n in shares.items() if n} != {p.symbol: p.qty for p in positions if p.qty}:
        raise ValueError("position and fill history disagree")
    return fills


def reserve(db, key, cid):
    """Commit intent before submission. An uncertain outcome blocks further entries."""
    if db.execute("SELECT 1 FROM submissions WHERE account=?", (key,)).fetchone():
        raise ValueError("unconfirmed submission requires broker reconciliation")
    db.execute("INSERT INTO submissions VALUES(?,?)", (key, cid))
    db.commit()
    db.execute("BEGIN IMMEDIATE")


def acknowledge(db, key, cid):
    db.execute("DELETE FROM submissions WHERE account=? AND id=?", (key, cid))
