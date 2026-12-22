#!/usr/bin/env python3
"""Fill the 5-minute bar archive (``stockanalyzer/bar_archive.py``) and report on it.

    python -m scripts.archive_bars init                      # create the two tables
    python -m scripts.archive_bars fetch SNDK SOXL           # these tickers
    python -m scripts.archive_bars daily [--new 3]           # the scheduled run
    python -m scripts.archive_bars status                    # coverage, no requests
    python -m scripts.archive_bars export DIR                # portable copy, no requests
    python -m scripts.archive_bars import DIR                # load a copy into this database

``daily`` first adds the finished sessions of every ticker already in the archive, then
backfills up to ``--new`` tickers that are not complete yet, in the order of
``.claude/skills/bar-archive/tickers.txt`` (then the radar's tickers, when the archive
shares the app's database). A ticker that is up to date costs no request.

``export`` / ``import`` move the archive between databases: export from the old one,
point ``BAR_ARCHIVE_URL`` at the new one, ``init``, then import.

Needs ``BAR_ARCHIVE_URL`` (the archive's database) and ``TWELVEDATA_HISTORY_KEY``, from
the environment or the nearest ``.env``. ``DATABASE_URL`` is never used as a fallback,
so a missing setting cannot write to the app's database by accident.

Exit: 0 = done, 1 = a ticker or file failed, 2 = not configured.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path

import pandas as pd
from dotenv import dotenv_values, find_dotenv
from sqlalchemy import create_engine, inspect, select

from stockanalyzer import bar_archive
from stockanalyzer.config import redact_database_url
from stockanalyzer.db.models import ArchivedBar, BarArchiveState, Base, SwingWatchItem
from stockanalyzer.db.repositories.bar_archive import BarArchiveRepository, normalize
from stockanalyzer.db.session import bound_engine, session_scope

TICKERS = Path(__file__).resolve().parent.parent / ".claude/skills/bar-archive/tickers.txt"
MANIFEST = "manifest.json"
_TABLES = [ArchivedBar.__table__, BarArchiveState.__table__]


class NotConfigured(RuntimeError):
    pass


def setting(name: str) -> str:
    value = os.getenv(name) or dotenv_values(find_dotenv()).get(name) or ""
    if not value.strip():
        raise NotConfigured(f"{name} is not set (environment or .env)")
    return value.strip()


def open_engine(url: str):
    for plain in ("postgres://", "postgresql://"):      # what most hosts hand out
        if url.startswith(plain):
            url = "postgresql+psycopg://" + url[len(plain):]
    return create_engine(url, pool_pre_ping=True)


def init(engine) -> str:
    """Create the archive's tables in a database of its own. In the app's database
    they come from the Alembic revision: creating them here, or upgrading it ahead of
    the deployed code, would break the app's next start."""
    have = set(inspect(engine).get_table_names())
    if {t.name for t in _TABLES} <= have:
        return "tables already exist"
    if "alembic_version" in have:
        raise NotConfigured("this is an app database: deploy the release that contains "
                            "revision 20261222_01, which creates the tables")
    Base.metadata.create_all(engine, tables=_TABLES)
    return "tables created"


def require_tables(engine) -> None:
    if not {t.name for t in _TABLES} <= set(inspect(engine).get_table_names()):
        raise NotConfigured("the archive tables do not exist yet: run `init`")


def wanted(engine, path: Path = TICKERS) -> list[str]:
    """Tickers to cover, in order: the list file, then the radar's own tickers."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    names = [t for line in lines for t in line.split("#")[0].split()]
    if inspect(engine).has_table(SwingWatchItem.__tablename__):
        with session_scope() as s:
            names += s.scalars(select(SwingWatchItem.ticker).distinct()
                               .order_by(SwingWatchItem.ticker))
    return list(dict.fromkeys(normalize(n) for n in names))


def _show(result: bar_archive.Result) -> None:
    print(f"{result.ticker:<6} {result.status:<10} requests {result.requests:>3} · bars "
          f"{result.bars:>7,} · through {result.covered_through or '-'}"
          + (f" · {result.note}" if result.note else ""), flush=True)


def run(tickers: list[str], client, repo, target=None) -> list[bar_archive.Result]:
    states, results = repo.states(), []
    for ticker in dict.fromkeys(normalize(t) for t in tickers):
        result = bar_archive.update(ticker, client, repo, target, states.get(ticker))
        _show(result)
        results.append(result)
        if client.left <= 0 or "allowance" in result.note:
            print("Request allowance used; the next run continues from here.")
            break
    return results


def daily(engine, client, repo, new: int, target=None) -> list[bar_archive.Result]:
    target = target or bar_archive.last_finished_session()
    states = repo.states()
    # A long-stalled backfill counts as new work, so it cannot starve the daily updates.
    recent = target - bar_archive.timedelta(days=bar_archive.WINDOW_DAYS)
    held = [t for t, s in states.items() if s["covered_through"] and s["covered_through"] >= recent]
    todo = [t for t in [*states, *wanted(engine)] if t not in held]
    todo = list(dict.fromkeys(todo))
    print(f"{len(held)} archived, {len(todo)} still to backfill, last session {target}")
    return run([*held, *todo[:new]], client, repo, target)


def status(repo) -> None:
    states, totals = repo.states(), repo.totals()
    target = bar_archive.last_finished_session()
    for ticker, state in states.items():
        bars = bar_archive.load(ticker, repo=repo)
        last = state["covered_through"]
        cov = bar_archive.coverage(bars, state["first_available"], last or target)
        behind = "up to date" if last and last >= target else f"behind {target}"
        print(f"{ticker:<6} {state['first_available']} .. {last} · {totals.get(ticker, 0):>7,} bars · "
              f"{cov['sessions']} sessions · {behind} · missing {len(cov['missing'])} · "
              f"thin {len(cov['thin'])}")
        for name in ("missing", "thin"):
            if cov[name]:
                shown = ", ".join(map(str, cov[name][:8]))
                print(f"       {name}: {shown}{' …' if len(cov[name]) > 8 else ''}")
    if not states:
        print("The archive is empty.")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(repo, folder: Path) -> None:
    """One gzipped CSV of raw bars per ticker, and a manifest with each ticker's state
    and checksum. The manifest is written last: without it there is no export."""
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / MANIFEST
    manifest.unlink(missing_ok=True)
    tickers = {}
    for ticker, state in repo.states().items():
        bars = repo.load(ticker)
        path = folder / f"{ticker}.csv.gz"
        bars.to_csv(path, index_label="bar_time", date_format="%Y-%m-%dT%H:%M:%SZ")
        tickers[ticker] = {**{k: str(v) if v else None for k, v in state.items()},
                           "bars": len(bars), "sha256": _sha256(path)}
        print(f"{ticker:<6} exported {len(bars):>7,} bars · through {state['covered_through']}",
              flush=True)
    manifest.write_text(json.dumps({"provider": repo.provider, "interval": repo.interval,
                                    "tickers": tickers}, indent=1), encoding="utf-8")


def import_(repo, folder: Path) -> bool:
    """Load an export. A ticker the database already holds as far is left alone; an
    older or partial one is replaced whole, as a split may have rescaled its prices.
    Each ticker is one transaction and is read back, so an interrupted run can be repeated."""
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise NotConfigured(f"no {MANIFEST} in {folder}: not a finished export") from None
    if (manifest["provider"], manifest["interval"]) != (repo.provider, repo.interval):
        raise NotConfigured("the export is from another provider or interval")
    states, ok = repo.states(), True
    for ticker, item in manifest["tickers"].items():
        first = date.fromisoformat(item["first_available"])
        through = date.fromisoformat(item["covered_through"]) if item["covered_through"] else None
        held = states.get(ticker)
        if held and (held["covered_through"] or date.min) >= (through or date.min):
            print(f"{ticker:<6} already saved through {held['covered_through']}", flush=True)
            continue
        path = folder / f"{ticker}.csv.gz"
        if not path.exists() or _sha256(path) != item["sha256"]:
            print(f"{ticker:<6} failed: {path.name} is missing or damaged", flush=True)
            ok = False
            continue
        bars = pd.read_csv(path, index_col="bar_time", float_precision="round_trip").astype(float)
        bars.index = pd.DatetimeIndex(pd.to_datetime(bars.index, utc=True))
        repo.save(ticker, bars, first_available=first, covered_through=through, replace=True)
        stored = repo.load(ticker)
        same = (len(stored) == item["bars"] and (stored.index == bars.index).all()
                and (stored.to_numpy() == bars.to_numpy()).all())
        print(f"{ticker:<6} {'imported' if same else 'failed: differs after import'} "
              f"{len(stored):>7,} bars · through {through}", flush=True)
        ok = ok and bool(same)
    return ok


def main(argv: list[str] | None = None) -> int:
    try:                                   # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("status")
    fetch = sub.add_parser("fetch")
    fetch.add_argument("tickers", nargs="+")
    day = sub.add_parser("daily")
    day.add_argument("--new", type=int, default=3, help="tickers to backfill per run")
    for name in ("export", "import"):
        sub.add_parser(name).add_argument("folder", type=Path)
    for p in (fetch, day):
        p.add_argument("--budget", type=int, default=700,
                       help="most requests this run may use (the free plan has 800 a day)")
    a = ap.parse_args(argv)
    try:
        url = setting("BAR_ARCHIVE_URL")
        engine = open_engine(url)
        print(f"archive: {redact_database_url(url)}")
        if a.command == "init":
            print(init(engine))
            return 0
        require_tables(engine)
        repo = BarArchiveRepository()
        with bound_engine(engine):
            if a.command == "status":
                status(repo)
                return 0
            if a.command == "export":
                export(repo, a.folder)
                return 0
            if a.command == "import":
                return 0 if import_(repo, a.folder) else 1
            client = bar_archive.TwelveDataHistory(setting("TWELVEDATA_HISTORY_KEY"),
                                                   budget=a.budget)
            results = (run(a.tickers, client, repo) if a.command == "fetch"
                       else daily(engine, client, repo, a.new))
    except NotConfigured as exc:
        print(f"Not configured: {exc}", file=sys.stderr)
        return 2
    print(f"requests used: {client.used}")
    return 1 if any(r.status == "failed" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
