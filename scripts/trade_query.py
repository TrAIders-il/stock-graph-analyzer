#!/usr/bin/env python3
"""Ask free-form questions about one user's trades (read-only).

Copies the user's trade rows out of the application database with fixed SELECTs,
loads them into an in-memory database with friendly columns (ET dates, R, score
band, ...) and runs the question there. The SQL being asked never reaches the real
database, so no question can change or lock it. Used by the ``trade-query`` skill.

    python -m scripts.trade_query catalog
    python -m scripts.trade_query inspect --strategy sb-mkt --period december
    python -m scripts.trade_query sql "SELECT ticker, r FROM closed_trades ORDER BY r DESC LIMIT 10"
    python -m scripts.trade_query schema

Source, first match wins (environment, then .local/trade-export.env, then .env):

    --local            .local/dev.db
    TRADES_DB_URL      a database connection string
    TRADES_SSH + TRADES_DIR   psql inside the server's db container, over SSH

TRADES_USER names the app account; optional when only one active account exists
(connection string only).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from stockanalyzer import costs

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILES = (ROOT / ".local" / "trade-export.env", ROOT / ".env")
CACHE_DIR = ROOT / ".local" / "trade-query"
ET = ZoneInfo("America/New_York")
KEYS = ("TRADES_DB_URL", "TRADES_SSH", "TRADES_DIR", "TRADES_USER", "TRADES_COMPOSE")

# name -> (SELECT for one user's rows); ``{uid}`` is the dialect's user parameter.
SOURCES = {
    "trades": "SELECT * FROM trades WHERE user_id = {uid}",
    "journal": "SELECT * FROM paper_trades WHERE user_id = {uid}",
    "events": "SELECT e.* FROM trade_events e JOIN trades t ON t.id = e.trade_id "
              "WHERE t.user_id = {uid}",
    "checks": "SELECT c.* FROM trade_swing_checks c JOIN trades t ON t.id = c.trade_id "
              "WHERE t.user_id = {uid}",
    "signals": "SELECT s.* FROM trade_signals s JOIN trades t ON t.id = s.trade_id "
               "WHERE t.user_id = {uid}",
}

TABLES = {
    "trades": ["id", "ticker", "strategy", "setup", "label", "score", "score_band", "kind",
               "status", "close_reason", "opened_at", "closed_at", "open_date", "close_date",
               "close_month", "weekday", "entry_time", "hold_min", "entry", "init_stop",
               "stop", "target", "trigger_price", "exit_price", "stake", "shares", "pnl_pct",
               "pnl_usd", "gross_usd", "fee_usd", "drag_usd", "cost_basis", "risk_pct", "r", "mfe_pct", "mae_pct", "win", "managed",
               "stop_moves", "entry_rvol", "planned_rr", "cohort_id", "idea_id", "guidance", "snapshot"],
    "journal": ["id", "recorded_at", "record_date", "ticker", "level", "score", "setup", "kind",
                "entry", "stop", "target", "rr", "status", "result_pct", "guidance", "payload"],
    "events": ["trade_id", "at", "kind", "detail", "price", "old_stop", "new_stop", "fraction"],
    "checks": ["trade_id", "name", "ok", "na", "detail", "weight"],
    "signals": ["trade_id", "timeframe", "name", "direction", "strength", "category",
                "evidence"],
}

# closed_trades matches the app's report card (cancelled orders excluded); ideas
# matches virtualbook.algorithm_correctness (one row per opportunity, managed left out).
VIEWS = """
CREATE VIEW closed_trades AS SELECT * FROM trades
  WHERE status = 'closed' AND COALESCE(close_reason, '') <> 'cancelled';
CREATE VIEW open_trades AS SELECT * FROM trades WHERE status IN ('open', 'pending');
CREATE VIEW ideas AS
  SELECT COALESCE(idea_id, id) AS idea_id, MIN(ticker) AS ticker, MIN(setup) AS setup,
         MIN(score) AS score, MIN(score_band) AS score_band, MIN(close_date) AS close_date,
         MIN(close_month) AS close_month, COUNT(*) AS n_trades,
         GROUP_CONCAT(DISTINCT strategy) AS strategies,
         ROUND(AVG(pnl_pct), 2) AS pnl_pct, ROUND(AVG(r), 2) AS r,
         ROUND(AVG(pnl_pct), 2) > 0 AS win
  FROM closed_trades WHERE managed = 0 GROUP BY COALESCE(idea_id, id);
"""


# --- configuration and loading ------------------------------------------------

def read_config(files=CONFIG_FILES) -> dict[str, str]:
    """TRADES_* settings; the environment wins, then the first file that has the key."""
    out = {k: os.environ[k] for k in KEYS if os.environ.get(k)}
    for path in files:
        if not Path(path).is_file():
            continue
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip().removeprefix("export ")
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not sep or key not in KEYS or out.get(key):
                continue
            if value[:1] in ("'", '"'):
                value = value[1:].partition(value[0])[0]
            else:
                value = re.split(r"\s+#", value)[0].strip()
            if value:
                out[key] = value
    return out


def fetch_url(url: str, username: str | None) -> dict:
    from sqlalchemy import create_engine, inspect, text

    if url.startswith("sqlite:///"):
        path = Path(url.removeprefix("sqlite:///"))
        if not path.is_file():
            raise SystemExit(f"No SQLite file at {path}")
        url = f"sqlite:///file:{path.resolve().as_posix()}?mode=ro&uri=true"
        engine = create_engine(url)
    else:
        url = re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", url)
        engine = create_engine(url, connect_args={"connect_timeout": 10},
                               execution_options={"postgresql_readonly": True,
                                                  "isolation_level": "REPEATABLE READ"})
    try:
        with engine.connect() as conn:
            if username:
                users = conn.execute(text("SELECT id, username FROM users WHERE username = :u"),
                                     {"u": username.strip().lower()}).all()
            else:
                users = conn.execute(text(
                    "SELECT id, username FROM users WHERE is_active ORDER BY username")).all()
            if not users:
                raise SystemExit(f"No user named {username!r}" if username else "No active user")
            if len(users) > 1:
                raise SystemExit("Several accounts exist; set TRADES_USER or --user to one of: "
                                 + ", ".join(u.username for u in users))
            existing = set(inspect(conn).get_table_names())
            data = {"username": users[0].username}
            for name, sql in SOURCES.items():
                table = re.search(r"FROM (\w+)", sql).group(1)
                rows = (conn.execute(text(sql.format(uid=":uid")), {"uid": users[0].id})
                        .mappings().all() if table in existing else [])
                data[name] = [{k: v for k, v in r.items() if k != "user_id"} for r in rows]
            return data
    finally:
        engine.dispose()


def ssh_sql() -> str:
    parts = ",\n".join(
        f"  '{name}', COALESCE((SELECT json_agg(x) FROM ({sql.format(uid='u.id')}) x), '[]'::json)"
        for name, sql in SOURCES.items())
    return ("SET default_transaction_read_only = on;\n"
            f"SELECT json_build_object('username', u.username,\n{parts})\n"
            "FROM users u WHERE u.username = lower(:'uname');\n")


def fetch_ssh(cfg: dict[str, str], username: str | None) -> dict:
    if not cfg.get("TRADES_DIR") or not username:
        raise SystemExit("SSH mode needs TRADES_DIR and TRADES_USER as well")
    if not re.fullmatch(r"[A-Za-z0-9._@-]+", username):
        raise SystemExit("TRADES_USER has unexpected characters")
    if cfg["TRADES_SSH"].startswith("-"):
        raise SystemExit("TRADES_SSH must be user@host")
    psql = ("psql -X -q -At -v ON_ERROR_STOP=1 "
            f'-v uname={username} -U "$POSTGRES_USER" -d "$POSTGRES_DB"')
    remote = (f"cd {shlex.quote(cfg['TRADES_DIR'])} && "
              f"{cfg.get('TRADES_COMPOSE') or 'docker compose'} exec -T db sh -c {shlex.quote(psql)}")
    try:
        done = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                               cfg["TRADES_SSH"], remote],
                              input=ssh_sql().encode(), capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"SSH to the server failed: {exc}") from exc
    if done.returncode:
        raise SystemExit("Server query failed: " + done.stderr.decode(errors="replace").strip())
    text = done.stdout.decode("utf-8").strip()
    if not text:
        raise SystemExit(f"No user named {username!r} on the server")
    return json.loads(text)


def load_raw(args) -> tuple[dict, str]:
    """(raw rows, one-line description of where they came from)."""
    cfg = read_config()
    user = args.user or cfg.get("TRADES_USER")
    if args.local:
        url, where, user = f"sqlite:///{ROOT / '.local' / 'dev.db'}", "local dev.db", args.user
    elif cfg.get("TRADES_DB_URL"):
        url, where = cfg["TRADES_DB_URL"], "TRADES_DB_URL"
    elif cfg.get("TRADES_SSH"):
        url, where = None, "server over SSH"
    else:
        raise SystemExit("No database configured. Set TRADES_DB_URL (or TRADES_SSH, TRADES_DIR "
                         "and TRADES_USER) in .local/trade-export.env, or pass --local for the "
                         "local dev database.")
    ident = f"{url or (cfg['TRADES_SSH'], cfg.get('TRADES_DIR'), cfg.get('TRADES_COMPOSE'))}|{user}"
    cache = CACHE_DIR / f"{hashlib.sha256(ident.encode()).hexdigest()[:16]}.json"
    age = time.time() - cache.stat().st_mtime if cache.is_file() else math.inf
    if not args.local and not args.refresh and age < args.max_age * 60:
        raw = json.loads(cache.read_text(encoding="utf-8"))
        fresh = f"copied {age / 60:.0f} min ago"
    else:
        if url:
            from sqlalchemy.exc import SQLAlchemyError
            try:
                raw = fetch_url(url, user)
            except SQLAlchemyError as exc:
                # Only the driver's message: the full error may echo connection details.
                raise SystemExit("Database read failed: "
                                 f"{getattr(exc, 'orig', None) or type(exc).__name__}") from None
        else:
            raw = fetch_ssh(cfg, user)
        if not args.local:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(raw, default=str), encoding="utf-8")
        fresh = "read just now"
    return raw, f"{where} · account {raw['username']} · {fresh}"


# --- friendly tables ----------------------------------------------------------

def _obj(value) -> dict:
    if isinstance(value, str):
        value = json.loads(value or "{}")
    return value if isinstance(value, dict) else {}


def _et(ts) -> datetime | None:
    return datetime.fromtimestamp(float(ts), ET) if ts else None


def _stamp(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else None


def score_band(score) -> str:
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "none"
    return "80+" if value >= 80 else "70-79" if value >= 70 else "60-69" if value >= 60 else "<60"


def shape_trade(raw: dict) -> dict:
    snap = _obj(raw.get("snapshot"))
    opened = _et(raw.get("activated_ts") or raw.get("opened_ts"))
    closed = _et(raw.get("closed_ts"))
    entry, stop = raw.get("entry"), raw.get("init_stop")
    risk = (entry - stop) / entry * 100 if entry and stop and entry > stop else None
    done = raw.get("status") == "closed" and raw.get("close_reason") != "cancelled"
    pnl = raw.get("pnl_pct")
    parts = costs.booked_pnl({**raw, "snapshot": snap}) if done else None
    return {
        **raw,
        "strategy": raw.get("trader"), "setup": snap.get("setup") or "?",
        "label": snap.get("label"), "score": snap.get("score"),
        "score_band": score_band(snap.get("score")),
        "opened_at": _stamp(opened), "closed_at": _stamp(closed),
        "open_date": opened and opened.date().isoformat(),
        "close_date": closed and closed.date().isoformat(),
        "close_month": closed and closed.strftime("%Y-%m"),
        "weekday": opened and opened.strftime("%a"),
        "entry_time": opened and f"{opened:%H}:{opened.minute // 30 * 30:02d}",
        "hold_min": round((closed - opened).total_seconds() / 60) if done and opened and closed else None,
        "risk_pct": risk and round(risk, 2),
        "r": round(pnl / risk, 2) if done and risk and pnl is not None else None,
        "win": int(pnl > 0) if done and pnl is not None else None,
        "gross_usd": parts and round(parts.gross_usd, 2),
        "drag_usd": parts and parts.drag_usd, "cost_basis": parts and parts.basis,
        "managed": int(bool(raw.get("managed"))),
        "planned_rr": snap.get("rr"), "guidance": snap.get("guidance"),
        "snapshot": json.dumps(snap),
    }


def shape_journal(raw: dict) -> dict:
    payload = _obj(raw.get("payload"))
    at = _et(raw.get("ts"))
    return {**payload, **raw, "recorded_at": _stamp(at),
            "record_date": at and at.date().isoformat(), "payload": json.dumps(payload)}


def build(raw: dict) -> sqlite3.Connection:
    rows = {
        "trades": [shape_trade(r) for r in raw["trades"]],
        "journal": [shape_journal(r) for r in raw["journal"]],
        "events": [{**r, "at": _stamp(_et(r.get("ts")))} for r in raw["events"]],
        "checks": raw["checks"], "signals": raw["signals"],
    }
    conn = sqlite3.connect(":memory:")
    for table, cols in TABLES.items():
        conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
        conn.executemany(
            f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})",
            [[json.dumps(v) if isinstance(v := r.get(c), (dict, list)) else v for c in cols]
             for r in rows[table]])
    conn.executescript(VIEWS)
    conn.commit()
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
               sqlite3.SQLITE_RECURSIVE}
    # Questions may only read: no ATTACH, no writes, no PRAGMA.
    conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in allowed
                        else sqlite3.SQLITE_DENY)
    return conn


# --- periods, strategies, formatting ------------------------------------------

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]


def parse_period(text: str | None, today: date | None = None) -> tuple[str, str]:
    """Inclusive (first, last) ISO dates. A bare month name is its latest occurrence."""
    today = today or datetime.now(ET).date()
    t = (text or "all").strip().lower()

    def month(y: int, m: int) -> tuple[str, str]:
        return date(y, m, 1).isoformat(), date(y, m, monthrange(y, m)[1]).isoformat()

    if t == "all":
        return "0000-01-01", "9999-12-31"
    if t in ("today", "yesterday"):
        d = (today - timedelta(days=t == "yesterday")).isoformat()
        return d, d
    if t in ("week", "last-week"):
        monday = today - timedelta(days=today.weekday() + (7 if t == "last-week" else 0))
        return monday.isoformat(), (monday + timedelta(days=6)).isoformat()
    if t == "month":
        return month(today.year, today.month)
    if t == "last-month":
        last = today.replace(day=1) - timedelta(days=1)
        return month(last.year, last.month)
    try:
        if m := re.fullmatch(r"([a-z]{3,9})(?:[ -](\d{4}))?", t):
            hits = [i for i, name in enumerate(MONTHS, 1) if name.startswith(m[1])]
            if len(hits) == 1:
                year = int(m[2]) if m[2] else today.year - (hits[0] > today.month)
                return month(year, hits[0])
        if m := re.fullmatch(r"(\d{4})-(\d{2})", t):
            return month(int(m[1]), int(m[2]))
        if m := re.fullmatch(r"last-(\d+)d", t):
            return (today - timedelta(days=int(m[1]) - 1)).isoformat(), today.isoformat()
        first, sep, last = t.partition("..")
        a, b = date.fromisoformat(first), date.fromisoformat(last if sep else first)
        if a <= b:
            return a.isoformat(), b.isoformat()
    except ValueError:
        pass
    raise SystemExit(f"Can't read period {text!r}. Use december, 2026-12, 2026-12-01..2026-12-15, "
                     "today, yesterday, week, last-week, month, last-month, last-30d or all.")


def match_strategy(conn, text: str) -> tuple[str, list[str]]:
    """(column, values): exact bot, exact setup, then partial bot, partial setup."""
    known = {c: [v for (v,) in conn.execute(f"SELECT DISTINCT {c} FROM trades ORDER BY 1") if v]
             for c in ("strategy", "setup")}
    want = text.strip().lower()
    for test in (lambda v: v.lower() == want, lambda v: want in v.lower()):
        for column, values in known.items():
            if hits := [v for v in values if test(v)]:
                return column, hits
    raise SystemExit(f"No strategy or setup matches {text!r}.\n"
                     f"Bots: {', '.join(known['strategy']) or '(none)'}\n"
                     f"Setups: {', '.join(known['setup']) or '(none)'}")


def fmt(column: str, value) -> str:
    if value is None:
        return "—"
    name = column.lower()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if name in ("win_rate", "win %"):
            return f"{value:.0f}%"
        if "usd" in name or "$" in name:
            return f"{'-' if value < 0 else '+'}${abs(value):,.2f}"
        if name == "risk_pct":
            return f"{value:.2f}%"
        if name.endswith(("_pct", "%")):
            return f"{value:+.2f}%"
        if name == "r" or name.endswith("_r"):
            return f"{value:+.2f}R"
        if isinstance(value, float):
            return f"{value:,.2f}".removesuffix(".00")
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown(columns: list[str], rows: list) -> str:
    if not rows:
        return "_No rows._"
    numeric = [any(isinstance(r[i], (int, float)) for r in rows) for i in range(len(columns))]
    lines = ["| " + " | ".join(columns) + " |",
             "|" + "|".join("---:" if n else "---" for n in numeric) + "|"]
    lines += ["| " + " | ".join(fmt(c, v) for c, v in zip(columns, r)) + " |" for r in rows]
    return "\n".join(lines)


def to_csv(columns: list[str], rows: list) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return buf.getvalue()


def query(conn, sql: str, params=()) -> tuple[list[str], list]:
    cur = conn.execute(sql, params)
    return [d[0] for d in cur.description or []], cur.fetchall()


# --- commands -----------------------------------------------------------------

AGG = """COUNT(*) AS trades, SUM(win) AS wins, 100.0 * AVG(win) AS win_rate,
  AVG(pnl_pct) AS avg_pct, AVG(r) AS avg_r, SUM(r) AS total_r, SUM(pnl_usd) AS total_usd"""


def catalog(conn) -> str:
    def table(sql: str) -> str:
        return markdown(*query(conn, sql))
    return "\n\n".join([
        "## Strategies (bots)",
        table(f"""SELECT strategy, MIN(close_date) AS first, MAX(close_date) AS last, {AGG}
                  FROM closed_trades GROUP BY strategy ORDER BY total_usd DESC"""),
        "## Setups",
        table(f"SELECT setup, {AGG} FROM closed_trades GROUP BY setup ORDER BY total_usd DESC"),
        "## Months (by close date)",
        table(f"SELECT close_month, {AGG} FROM closed_trades GROUP BY close_month ORDER BY 1"),
        "## Rows",
        table("""SELECT 'closed trades' AS what, COUNT(*) AS rows FROM closed_trades
                 UNION ALL SELECT 'cancelled orders', COUNT(*) FROM trades
                   WHERE close_reason = 'cancelled'
                 UNION ALL SELECT 'open / armed', COUNT(*) FROM open_trades
                 UNION ALL SELECT 'journal alerts', COUNT(*) FROM journal"""),
    ])


def inspect_report(conn, strategy: str | None, period: str | None, ticker: str | None,
                   top: int) -> str:
    first, last = parse_period(period)
    where, params, title = ["close_date BETWEEN ? AND ?"], [first, last], ["All strategies"]
    scope, scope_params = ["1 = 1"], []
    if strategy:
        column, values = match_strategy(conn, strategy)
        scope.append(f"{column} IN ({', '.join('?' * len(values))})")
        scope_params += values
        title = [f"{'Bot' if column == 'strategy' else 'Setup'}: {', '.join(values)}"]
    if ticker:
        scope.append("ticker = ?")
        scope_params.append(ticker.upper())
        title.append(ticker.upper())
    title.append("all dates" if first.startswith("0000") else f"closed {first} to {last}")
    cond = " AND ".join(where + scope)
    params += scope_params

    def table(sql: str, p=None) -> str:
        return markdown(*query(conn, sql, params if p is None else p))

    out = ["# " + " · ".join(title)]
    n = query(conn, f"SELECT COUNT(*) FROM closed_trades WHERE {cond}", params)[1][0][0]
    if n:
        out += ["## Summary", table(f"""SELECT {AGG}, SUM(gross_usd) AS before_costs_usd,
            SUM(fee_usd) AS fees_usd, SUM(drag_usd) AS execution_usd,
            AVG(hold_min) AS avg_hold_min,
            100.0 * SUM(CASE WHEN win = 1 THEN pnl_usd ELSE 0 END)
              / NULLIF(-SUM(CASE WHEN win = 0 THEN pnl_usd ELSE 0 END), 0) / 100.0
              AS profit_factor
            FROM closed_trades WHERE {cond}""")]
        ideas = query(conn, f"""SELECT COUNT(DISTINCT COALESCE(idea_id, id))
                                FROM closed_trades WHERE {cond}""", params)[1][0][0]
        note = f"{n} trades from {ideas} distinct ideas."
        if ideas < 30:
            note += " Small sample: a description of what happened, not evidence of an edge."
        out.append(f"_{note}_")
        for heading, key in (("By bot", "strategy"), ("By setup", "setup"),
                             ("By month", "close_month"), ("By day", "close_date"),
                             ("By exit reason", "close_reason"), ("By ticker", "ticker"),
                             ("By entry time (ET, 30-min bucket)", "entry_time")):
            cols, rows = query(conn, f"""SELECT {key}, {AGG} FROM closed_trades WHERE {cond}
                GROUP BY {key} ORDER BY {'1' if key in ('close_month', 'close_date', 'entry_time')
                                         else 'total_usd DESC'}""", params)
            if len(rows) > 1 or key == "close_reason":
                if key == "close_date" and len(rows) > 31:
                    continue   # the month table covers long periods
                extra = f"\n\n_Top 20 of {len(rows)}._" if len(rows) > 20 and key == "ticker" else ""
                out += [f"## {heading}",
                        markdown(cols, rows[:20] if key == "ticker" else rows) + extra]
        detail = ("closed_at, ticker, strategy, setup, entry, exit_price, close_reason, hold_min, "
                  "pnl_pct, r, mfe_pct, mae_pct, pnl_usd")
        out += ["## Best trades", table(f"""SELECT {detail} FROM closed_trades
                    WHERE {cond} AND win = 1 ORDER BY pnl_pct DESC LIMIT {top}"""),
                "## Worst trades", table(f"""SELECT {detail} FROM closed_trades
                    WHERE {cond} AND win = 0 ORDER BY pnl_pct LIMIT {top}""")]
    else:
        out.append("No closed trades match.")
        span = query(conn, f"""SELECT MIN(close_date), MAX(close_date), COUNT(*)
                     FROM closed_trades WHERE {' AND '.join(scope)}""", scope_params)[1][0]
        if span[2]:
            out.append(f"Outside this period there are {span[2]}, from {span[0]} to {span[1]}.")
    cols, rows = query(conn, f"""SELECT ticker, strategy, status, opened_at, entry, stop, target
                       FROM open_trades WHERE {' AND '.join(scope)} ORDER BY opened_at""",
                       scope_params)
    if rows:
        out += ["## Open or armed now", markdown(cols, rows)]
    return "\n\n".join(out)


def schema() -> str:
    out = [f"{t}: {', '.join(cols)}" for t, cols in TABLES.items()]
    out += ["closed_trades: trades that closed, cancelled orders excluded (same columns)",
            "open_trades: status open or pending (same columns)",
            "ideas: idea_id, ticker, setup, score, score_band, close_date, close_month, "
            "n_trades, strategies, pnl_pct, r, win  (one row per idea, managed exits excluded)"]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--local", action="store_true", help="read .local/dev.db")
    common.add_argument("--user", help="app account (default: TRADES_USER)")
    common.add_argument("--refresh", action="store_true", help="ignore the cached copy")
    common.add_argument("--max-age", type=float, default=10, help="cache minutes (default 10)")
    parser = argparse.ArgumentParser(description="Ask questions about trades (read-only)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("schema", help="tables and columns")
    sub.add_parser("catalog", parents=[common], help="strategies, setups, months with data")
    p = sub.add_parser("inspect", parents=[common], help="full report for a strategy / period")
    p.add_argument("--strategy", help="bot or setup name, partial is fine")
    p.add_argument("--period", help="december, 2026-12, A..B, week, last-30d, all")
    p.add_argument("--ticker")
    p.add_argument("--top", type=int, default=5)
    p = sub.add_parser("sql", parents=[common], help="run one SELECT")
    p.add_argument("query", help="SQL text, or - to read stdin")
    p.add_argument("--limit", type=int, default=50, help="rows shown (0 = all)")
    p.add_argument("--csv", metavar="FILE", help="also save every row as CSV")
    args = parser.parse_args(argv)

    if args.command == "schema":
        print(schema())
        return
    raw, source = load_raw(args)
    conn = build(raw)
    if args.command == "catalog":
        print(catalog(conn))
    elif args.command == "inspect":
        print(inspect_report(conn, args.strategy, args.period, args.ticker, max(1, args.top)))
    else:
        text = sys.stdin.read() if args.query == "-" else args.query
        try:
            columns, rows = query(conn, text)
        except (sqlite3.Error, sqlite3.Warning) as exc:
            raise SystemExit(f"Query failed: {exc}\n\n{schema()}") from exc
        shown = rows[:args.limit] if args.limit > 0 else rows
        print(markdown(columns, shown))
        if len(shown) < len(rows):
            print(f"\n_Showing {len(shown)} of {len(rows)} rows._")
        if args.csv:
            path = Path(args.csv)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(to_csv(columns, rows), encoding="utf-8-sig", newline="")
            print(f"\nSaved {len(rows)} rows to {path}")
    print(f"\n_Source: {source}. Times are New York time._")


if __name__ == "__main__":
    main()
