"""python -m stockanalyzer.portfoliobots run | loop | status | import <bot> <state.json>

run     bring every account up to date once
loop    the worker: every PORTFOLIO_BOTS_INTERVAL_SECONDS (default 1800) check whether a
        close has finished since the last update and, if so, run; a run that finds no
        new day (data not out yet, a holiday) is retried after PORTFOLIO_BOTS_RETRY_SECONDS
        (default 7200)
status  print each stored account
import  replace one account with an exported state file
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time

from stockanalyzer import portfoliobots as pb
from stockanalyzer.portfoliobots import rules

logger = logging.getLogger("stockanalyzer.portfoliobots")


def _seconds(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        return default
    return v if v > 0 else default


MAX_RUN_SECONDS = 3600      # a run that takes longer than this counts as stuck


def _beat(every: float) -> None:
    """Date the heartbeat file at the latest time the loop should come round again; the
    container's health check fails once that time has passed."""
    path = os.environ.get("PORTFOLIO_BOTS_HEARTBEAT")
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8"):
            pass
        until = time.time() + every + MAX_RUN_SECONDS
        os.utime(path, (until, until))
    except OSError:
        logger.exception("portfolio bots heartbeat not written")


def loop() -> int:
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    every = _seconds("PORTFOLIO_BOTS_INTERVAL_SECONDS", 1800)
    retry = _seconds("PORTFOLIO_BOTS_RETRY_SECONDS", 7200)
    last_try = 0.0
    while not stop.is_set():
        _beat(every)
        try:
            if pb.due() and time.time() - last_try >= retry:
                last_try = time.time()
                done = pb.run_once()
                if any(done.values()):
                    last_try = 0.0                   # caught up: next close runs on time
        except Exception:
            logger.exception("portfolio bots run failed")
        stop.wait(every)
    return 0


def status() -> None:
    for a in pb.accounts():
        st = a["state"]
        eq = rules.equity(st)
        print(f"{a['name']}: ${eq:,.0f} ({(eq / st['start_cash'] - 1) * 100:+.2f}%), last day {a['last_day']}, "
              f"updated {a['updated_at']:%Y-%m-%d %H:%M} UTC")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="python -m stockanalyzer.portfoliobots")
    ap.add_argument("cmd", choices=["run", "loop", "status", "import"])
    ap.add_argument("bot", nargs="?", choices=list(pb.BOTS))
    ap.add_argument("file", nargs="?")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        pb.run_once()
    elif a.cmd == "loop":
        return loop()
    elif a.cmd == "status":
        status()
    else:
        if not (a.bot and a.file):
            ap.error("import needs <bot> <state.json>")
        with open(a.file, encoding="utf-8") as f:
            pb.import_state(a.bot, json.load(f))
    return 0


if __name__ == "__main__":
    sys.exit(main())
