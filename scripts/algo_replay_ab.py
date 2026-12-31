"""Real-history A/B for the intraday algorithm: every non-swing bot and every setup,
base vs change, on the same real bars.

The frozen probes in ``algo_probe.py`` check decisions on one synthetic day. This
replays REAL yfinance history on two source trees and compares, per bot and per
setup, the trades, win % and net R, so a change shows whether it moves the book
forward:

    python scripts/algo_replay_ab.py --base <ref> [--change <ref>] [--mode fast|full]
                                     [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                                     [--report out.md] [--json out.json] [TICKER ...]

- **Bots** (managed gap, reversals and scored variants) run through the replay simulator, ``replay_scan.scan_day``: the same
  book, fills and managed exits the replay page uses. Swing bots are left out.
- **Setups** (every ``setups.SETUPS`` variant of that tree) run through
  ``setups.harness.run_day``, the fast path. A tree without ``setups/`` has none, so
  a new setup shows as added and a deleted one as removed.
- ``--mode fast``: the ETF pairs (SNXX SNDQ NBIZ NBIS; NBIC is too illiquid to replay,
  NBIS stands in). ``--mode full``: the bots' tickers plus the ETF pairs. By default the book runs on selected days.
  Use --all-days for economic research. The setup harness runs every replayable day.
- The change is this working tree (uncommitted edits included) unless ``--change``
  names a ref; the base is a temporary checkout of ``--base``.
- History is fetched once and pickled under ``.local/replay-ab/hist/<date>``; later
  runs reuse the newest fetch until ``--refresh``, and both trees replay byte-identical
  bars. Results are cached under ``.local/replay-ab/cache`` by (hash of the tree's
  ``stockanalyzer`` code, ticker, history hash): an unchanged base replays once.
- Cost: the replay is ~12 s per ticker-day per tree (measured on INTC 2026-10-22);
  the setups harness adds well under a second. (tree, ticker) jobs run in parallel.

**Regression rule** (owner's choice, 2026-11-01: net R and win %; scoped and
noise-checked 2026-12-06): FAIL when the net R of the **existing** book (bots and
setups the base already has) falls, or when an existing bot/setup whose trades
changed loses net R or drops more than ``WIN_PCT_DROP`` points of win %, **and the
drop survives the noise check**: it must still be there once shock trades are left
out and the single worst date of the change is dropped. A drop that does not
survive is listed as noise-driven (review), not as a regression.

- **Added** bots and setups are judged on their own, not against the book: summing a
  new variant against zero made every new variant that lost in the sample a
  "regression" of a book that did not change. The report gives their own numbers,
  with and without shock trades and their best and worst dates.
- **Paired**: an added variant that takes the same entries as an existing one (same
  ticker, day, setup, clock, entry and stop: an exit variant) is compared with it
  on those entries, clustered by date (t, sign-flip p, both halves, without the
  best / worst date, without shock trades). The pairs use every entry, before the
  linked-ticker step, so both sides are judged on the same trades.
- **Shock trade**: one that held through a 10-minute swing of at least
  ``SHOCK_PCT`` % of price and ``SHOCK_X`` × the usual swing at that clock (median of
  the previous 20 sessions, so the open's normal churn is not a shock): an immediate
  jump or flush, either direction. The noise check leaves the whole ticker-day out on
  both sides.
- **Exceptional date**: the single worst date of the change, dropped by the noise
  check only when the change moved at least ``NOISE_MIN_DATES`` dates (one date
  among one or two is not an exception, it is the change). One such bar can stop a trade or make
  its whole result; it says little about the rule.

Exit: 0 = identical trades, 1 = trades differ without a regression, 3 = regression,
2 = could not run.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import json
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from pathlib import Path

if __package__:
    from . import algo_economics as economics
else:  # the isolated worker runs by path with python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import algo_economics as economics

MODES = economics.MODES
MAX_DAYS = {"fast": 20, "etf": 20, "full": 12}     # replayed ticker-days per ticker (bots)
MARKET = "QQQ"              # market proxy loaded beside the bars (setups' ctx.market)
GAP_PICK = 0.01             # a gap this size either way may become a Gap-and-Go day
WIN_PCT_DROP = 5.0          # points of win % an existing bot/setup may not lose
SHOCK_PCT = 4.0             # a 10-minute swing this size (% of price) ...
SHOCK_X = 3.0               # ... and this many times the usual swing at that clock
SHOCK_BARS = 2              # 2 five-minute bars = 10 minutes
FLIPS = 4000                # sign-flip draws for the paired test (seeded)
T_SIGNIFICANT = 2.0         # |t| by date that counts as a measured difference
NOISE_MIN_DATES = 3         # a worst date is "exceptional" only among this many changed
_EPS = 1e-9


def pick_days(hist: dict, max_days: int, start=None, end=None) -> list[dict]:
    """The ticker-days worth replaying for the bots: every day with a ≥1% gap (from
    the 09:30 open or the pre-market open, so a change to how the gap is measured
    still lands on a replayed day), then the widest-range days, where reversals
    and managed exits get exercised. Setups don't need this: they replay every day.
    Pure and cheap (5-minute bars only), so both trees replay the same days."""
    import pandas as pd
    i5, pcs = hist["i5"], hist["prev_close"]
    idx = i5.index.tz_localize(None) if i5.index.tz is not None else i5.index
    rows = []
    for d in hist["days"]:
        if (start is not None and d < pd.Timestamp(start)) or (end is not None and d > pd.Timestamp(end)):
            continue
        bars = i5[idx.normalize() == d]
        reg = bars.between_time("09:30", "15:55")
        pc = pcs.get(d)
        if reg.empty or not pc:
            continue
        o = float(reg["open"].iloc[0])
        gap = max(abs(o / pc - 1), abs(float(bars["open"].iloc[0]) / pc - 1))
        rng = (float(reg["high"].max()) - float(reg["low"].min())) / o
        rows.append({"day": f"{d:%Y-%m-%d}", "gap": round(gap * 100, 2),
                     "range": round(rng * 100, 2)})
    gaps = sorted((r for r in rows if r["gap"] >= GAP_PICK * 100), key=lambda r: -r["gap"])
    picked = {r["day"]: {**r, "why": "gap"} for r in gaps[:max_days]}
    for r in sorted(rows, key=lambda r: -r["range"]):
        if len(picked) >= max_days:
            break
        picked.setdefault(r["day"], {**r, "why": "range"})
    return sorted(picked.values(), key=lambda r: r["day"])


# --------------------------------------------------------------------------- #
# Worker: one tree, one ticker. Imports the tree's own code.
# --------------------------------------------------------------------------- #
def tree_fingerprint(tree: Path) -> str:
    """Hash of every ``stockanalyzer`` source file: any code change, decision path
    or input, gives a new key, so a cached result can never hide a change."""
    h = hashlib.sha256()
    for p in sorted((tree / "stockanalyzer").rglob("*.py")):
        h.update(p.relative_to(tree).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def packages() -> dict[str, str]:
    """The versions a decision or a session depends on. The same code on others is another run."""
    from importlib import metadata
    out = {"python": ".".join(map(str, sys.version_info[:3]))}
    for name in ("pandas", "numpy", "scipy", "exchange-calendars"):
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = "missing"
    return out


def replay_scan_spread(t):
    # force_flat uses close_position with no spread. Only Friday management
    # explicitly subtracts a spread before the final bar's close in scan_day.
    from stockanalyzer.manage import _SPREAD_PER_SHARE
    return _SPREAD_PER_SHARE if t["why"] == "weekend_flat" else 0.0


def _bots_rows(replay, replay_scan, hist, ticker, day) -> dict:
    """One replay day boiled down to the non-swing bots."""
    keep = {name for name, _ in replay.GAP_BOTS}
    keep |= {cfg.name for cfg in (*replay.reversal.REVERSAL_VARIANTS,
                                  *getattr(replay.reversal, "REVERSAL_CANDIDATES", ()))}
    setup_names = {cfg.name for m in getattr(replay, "SETUPS", {}).values() for cfg in m.VARIANTS}
    scored = {b.name for b in getattr(getattr(replay, "scored_bots", None), "BOTS", ())}
    keep |= scored
    # Older scan schemas dropped original stop, shares and fees. Retain the
    # actual book rows on BOTH sides without substituting the driver's rules.
    from unittest.mock import patch
    scorecard = replay.scorecard
    originals = {}

    def capture(*args, **kwargs):
        card = scorecard(*args, **kwargs)
        for pos in card["book"]:
            if pos.get("close_reason") != "cancelled":
                key = pos["trader"]
                if key in originals:
                    raise ValueError(f"duplicate trader on one symbol-day: {key}")
                originals[key] = pos
        return card

    with patch.object(replay, "scorecard", capture):
        row = asdict(replay_scan.scan_day(hist, ticker, day))
    if not row.get("complete", True):
        raise ValueError("incomplete session")
    trades, replayed_setups = [], []
    for t in row.get("trades") or []:
        if t["trader"] in keep:
            fam = ("scored" if t["trader"] in scored else
                   "orb" if t["trader"].startswith("bot-gap") else "rev")
            p = originals[t["trader"]]
            modern = (p.get("snapshot") or {}).get("execution_version") == 2
            spread = replay_scan_spread(t) if p.get("managed") and not modern else 0.0
            trades.append({**t, "family": fam, "stop": p.get("init_stop") or p["stop"],
                           "target": p["target"], "stake": p["stake"], "shares": p["shares"],
                           "fee_usd": p["fee_usd"], "managed": bool(p.get("managed")),
                           "raw_exit": t["exit"] + spread})
        elif t["trader"] in setup_names:
            replayed_setups.append(t)             # setups the tree's replay also ran
    return {"ticker": ticker, "day": row["day"], "error": row.get("error", ""),
            "trades": trades, "replayed_setups": replayed_setups,
            "signals": [s for s in row.get("signals") or [] if s["bot"] in keep]}


def parity(replayed: list[dict], harness: list[dict], unfilled=()) -> list[str]:
    """Replay-book setup trades vs the harness's for one day: same variants, entry
    clock, entry price and gross R (to 0.01), or a line saying what differs. A signal in
    ``unfilled`` (``_setup_trades``) is no trade on either side; the report names it."""
    replayed = [t for t in replayed if f"{t['in']} {t['trader']}" not in unfilled]

    def key(t):
        return (t["trader"], t["in"], round(float(t["entry"]), 2))
    a = {key(t): t.get("gross_r", t["r"]) for t in replayed}
    b = {key(t): t["gross_r"] for t in harness}
    out = [f"replay only {k}" for k in a.keys() - b.keys()]
    out += [f"harness only {k}" for k in b.keys() - a.keys()]
    out += [f"R differs {k}: replay {a[k]} vs harness {b[k]}" for k in a.keys() & b.keys()
            if a[k] is None or b[k] is None or abs(a[k] - b[k]) > 0.011]
    by_key = {key(t): t for t in harness}
    for row in replayed:
        other = by_key.get(key(row))
        if not other or "gross_r" not in row:
            continue
        if (row["out"] != other["held_until"] or
                any(abs(row[f] - other[f]) > 1e-6 for f in ("entry", "stop", "target", "shares", "fee_usd")) or
                abs(row["exit"] - other["raw_exit"]) > 1e-5 or
                abs(row["r"] - other["r"]) > .001):
            out.append(f"execution differs {key(row)}")
    if len(a) != len(replayed) or len(b) != len(harness):
        out.append("duplicate setup trade")
    return out


def lists_later(tree_setups) -> bool:
    """Can this tree's harness name the entries after a bot's first one of the day?"""
    import inspect
    return tree_setups is None or "every" in inspect.signature(tree_setups[1].run_day).parameters


def _setup_trades(tree_setups, hist, i, ticker, timeframe, live=(), unfilled=None) -> list[dict]:
    """Every setup variant of this tree on day ``i``, through the harness; for the ``live``
    ones also the entries after the first (``later``), where the tree can list them.

    A signal on the session's last bar has no later price to fill at, so it is no trade. An
    older harness booked it at that bar's close and never closed it: those go to ``unfilled``."""
    if tree_setups is None:
        return []
    setups, harness = tree_setups
    more = {"every": frozenset(live)} if lists_later(tree_setups) else {}
    variants = [(m, cfg) for m in setups.SETUPS.values() for cfg in m.VARIANTS]
    hh = {"i5": hist["i5"], "daily": hist["daily"].get("2Y", hist["daily"][timeframe.Y1]), "days": hist["days"],
          "ref": hist.get("ref"), "market_i5": hist.get("market_i5"), "market_sign": hist.get("market_sign", 1)}
    out = []
    last = harness.regular_bars(harness.asof.day_bars(hh["i5"], hh["days"][i])).index
    for t in harness.run_day(hh, i, variants, ticker=ticker, **more):
        if t["status"] == "open":
            if unfilled is None or not len(last) or t["t"] != f"{last[-1]:%H:%M}":
                raise ValueError(f"unresolved setup {t['variant']} at {t['t']}")
            unfilled.append(f"{t['t']} {t['variant']}")
            continue
        stake = harness.costs.STAKE_USD
        if "raw_exit" in t:
            raw_exit = t["raw_exit"]
        elif t["status"] == "eod":
            sess = harness.regular_bars(harness.asof.day_bars(hh["i5"], hh["days"][i]))
            raw_exit = float(sess.close.iloc[-1])
        elif t["status"] == "target":
            raw_exit = float(t["target"])
        else:
            raw_exit = t["entry"] + t["gross_r"] * (t["entry"] - t["stop"])
        out.append({"trader": t["variant"], "setup": t["setup"], "family": "setups",
                    "later": bool(t.get("later")),
                    "in": t["t"], "out": None, "entry": t["entry"], "exit": None,
                    "held_until": t.get("exit_t"),
                    "why": t["status"], "r": round(t["net_r"], 3),
                    "gross_r": round(t["gross_r"], 3),
                    "stop": t["stop"], "target": t["target"], "raw_exit": raw_exit,
                    "managed": bool(getattr(setups.SETUPS[t["setup"]], "MANAGED", False)),
                    "stake": stake, "shares": round(stake / t["entry"], 4),
                    "fee_usd": getattr(harness.costs, "round_trip_fee",
                                       lambda qty: harness.costs.ACCOUNT_FEE)(round(stake / t["entry"], 4))})
    return out


def worker(tree: Path, hist_dir: Path, out: Path, start: str | None, end: str | None,
           ticker: str, load_only: bool, cache_dir: Path | None = None,
           max_days: int | None = None, manifest_file: Path | None = None,
           side: str = "change") -> None:
    sys.path.insert(0, str(tree.resolve()))
    import pandas as pd
    from stockanalyzer import replay, replay_scan
    from stockanalyzer.data.schema import Timeframe
    try:
        from stockanalyzer import setups
        from stockanalyzer.setups import harness
        tree_setups = (setups, harness)
    except ImportError:
        if (tree / "stockanalyzer" / "setups").exists():
            raise
        tree_setups = None

    pk = hist_dir / f"{ticker}.pkl"
    t0 = time.time()
    picks_file = hist_dir / f"{ticker}.picks-{max_days}-{start}-{end}.json"
    if load_only:
        hist = pickle.loads(pk.read_bytes()) if pk.exists() else None
        if hist is None or replay.LONG not in hist["daily"]:      # saved before the longer charts
            hist = replay.load_history(ticker)
            pk.write_bytes(pickle.dumps(hist))
        if max_days:                              # chosen once, read by both trees
            picks_file.write_text(json.dumps(pick_days(hist, max_days, start, end)),
                                  encoding="utf-8")
        return
    # Both trees replay exactly what the driver froze, and check that they do.
    manifest = read_manifest(manifest_file)

    def frozen(t):
        return pickle.loads(frozen_bars(hist_dir, t, manifest))
    record = manifest["links"][ticker]
    hist = with_context(frozen(ticker), ticker, manifest, frozen)
    link = record["link"]
    exposure = f"{link['leverage']:+g}x {link['underlying']}" if link else record["kind"]
    expected = usable_days(manifest, ticker)
    picked = set(manifest["picked"][ticker]) if manifest.get("picked") else None
    live = set(manifest["strategies"][side])

    cache_file, cached = None, {}
    if cache_dir is not None:
        symbols = {ticker, manifest["market"]} | ({link["underlying"]} if link else set())
        fingerprint = hashlib.sha256(json.dumps(
            # Only the baseline may drop a legacy unfillable final-bar order.
            # Never reuse its exception when that tree is the candidate.
            [side, record, sorted(live), {t: manifest["data"][t] for t in sorted(symbols)}, packages()],
            sort_keys=True).encode())
        for dep in (Path(__file__), Path(economics.__file__)):
            fingerprint.update(hashlib.sha256(dep.read_bytes()).digest())
        key = f"{tree_fingerprint(tree)[:16]}-{ticker}-{fingerprint.hexdigest()[:16]}.json"
        cache_file = cache_dir / key
        if cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))

    lo = pd.Timestamp(start) if start else None
    hi = pd.Timestamp(end) if end else None
    days = list(hist["days"])
    # A cached row is reused only for a session this manifest calls usable.
    replayable = set(replay.replayable_days(hist)) & {pd.Timestamp(d) for d in expected}
    rows, hits = [], 0
    for i, d in enumerate(days):
        if (lo is not None and d < lo) or (hi is not None and d > hi) or d not in replayable:
            continue
        k = f"{d:%Y-%m-%d}"
        replay_it = picked is None or k in picked
        if (k in cached and not cached[k].get("error")
                and (cached[k].get("replayed") or not replay_it)):
            row = cached[k]
            if not replay_it:                     # keep only what this run covers
                row = {**row, "trades": [t for t in row["trades"] if t["family"] == "setups"],
                       "signals": [], "replayed": False, "parity": []}
            rows.append(row)
            hits += 1
            continue
        try:
            row = (_bots_rows(replay, replay_scan, hist, ticker, d) if replay_it else
                   {"ticker": ticker, "day": k, "error": "", "trades": [], "signals": []})
            row["replayed"] = replay_it
            row["unfilled"] = []
            found = _setup_trades(tree_setups, hist, i, ticker, Timeframe, live,
                                  row["unfilled"] if side == "base" else None)
            setups_today = [t for t in found or [] if not t["later"]]
            row["later"] = None if found is None else [t for t in found if t["later"]]
            if replay_it and "setups" in replay.BOT_KEYS:
                row["parity"] = parity(row.pop("replayed_setups", []), setups_today, row["unfilled"])
            row.pop("replayed_setups", None)
            row["trades"] += setups_today
            from stockanalyzer import traders
            parents = getattr(traders, "BASED_ON", {})
            for trade in row["trades"] + (row["later"] or []):
                trade["parent"] = parents.get(trade["trader"])
                trade["exposure"] = exposure
                trade["native_r"] = trade["r"]
                trade["fee_usd"] = economics.commission(trade["shares"])
                trade.update(economics.price_trade(trade, economics))
        except Exception as exc:                  # one bad day must not sink the run
            row = {"ticker": ticker, "day": k, "trades": [], "signals": [],
                   "error": f"{type(exc).__name__}: {exc}"}
        cached[k] = row
        rows.append(row)
    if cache_file is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cached, default=str), encoding="utf-8")
    if [r["day"] for r in rows] != expected:
        raise ValueError("output differs from the frozen session manifest")
    out.write_text(json.dumps({"rows": rows, "seconds": round(time.time() - t0, 1),
                               "lists_later": lists_later(tree_setups),
                               "cache_hits": hits}, default=str), encoding="utf-8")


def fetch_fund_names(tickers: list[str], hist_dir: Path) -> dict:
    """Cache confirmed instrument types and names alongside the bars."""
    path = hist_dir / "fund-names.json"
    names = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if any(not isinstance(x, dict) for x in names.values()):
        names = {}  # old empty arrays could be failed lookups
    missing = [t for t in tickers if t not in names]
    if missing:
        import yfinance as yf
        from stockanalyzer.etf_links import fund_names
        for t in missing:
            try:
                info = yf.Ticker(t).info or {}
                kind, labels = fund_names(info)
                if not kind or (not labels and str(info.get("quoteType")).upper() != "EQUITY"):
                    raise ValueError(f"unclassified instrument {t}")
                names[t] = {"kind": kind, "names": labels}
            except Exception as exc:
                raise ValueError(f"fund metadata unavailable for {t}") from exc
        path.write_text(json.dumps(names, indent=1), encoding="utf-8")
    return names


def freeze_links(tickers, hist, owner=None):
    """One mapping for the instrument, signal reference and account checks. Only a link the
    owner typed in overrides the fund's name; an unresolved fund stops the run."""
    from stockanalyzer import etf_links
    import re
    overrides = ({link.etf: link for link in etf_links.load(user_id=owner) if link.source == "user"}
                 if owner else {})
    names = fetch_fund_names([t for t in tickers if t not in overrides], hist)
    result = {}
    for t in tickers:
        record = names.get(t) if t not in overrides else {"kind": "ETF", "names": []}
        if not record or record.get("kind") not in ("ETF", "EQUITY"):
            raise ValueError(f"unclassified instrument {t}")
        link = overrides.get(t) or etf_links.classify(t, record["names"])
        if link.underlying == etf_links.UNKNOWN or (record["kind"] == "ETF" and not record["names"]
                                                    and not link.follows):
            raise ValueError(f"unresolved leveraged fund {t}")
        if not link.follows:
            link = None
        elif not link.leverage or not math.isfinite(link.leverage) or not re.fullmatch(
                r"[A-Z0-9.\-]+", link.underlying):
            raise ValueError(f"invalid reference for {t}")
        result[t] = {**record, "link": asdict(link) if link else None}
    return result


# --------------------------------------------------------------------------- #
# The manifest: everything a comparison depends on, frozen before any outcome.
# --------------------------------------------------------------------------- #
def manifest_id(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()[:16]


def write_manifest(manifest: dict, folder: Path) -> Path:
    """Save it under its own hash. Two runs at once never share a file unless it is the same."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"manifest-{manifest_id(manifest)}.json"
    if not path.exists():
        path.write_text(json.dumps(manifest, sort_keys=True, default=str, indent=1), encoding="utf-8")
    return path


def read_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if path.stem != f"manifest-{manifest_id(manifest)}":
        raise ValueError("the comparison's manifest was changed after it was frozen")
    return manifest


def frozen_bars(hist_dir: Path, ticker: str, manifest: dict) -> bytes:
    """The ticker's history, if it is still the one the manifest was made from."""
    raw = (hist_dir / f"{ticker}.pkl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["data"].get(ticker):
        raise ValueError(f"the bars of {ticker} changed after the manifest was frozen")
    return raw


def with_context(hist: dict, ticker: str, manifest: dict, load) -> dict:
    """``hist`` with the market and the underlying from the same frozen fetch.
    ``load(ticker)`` gives another history of it."""
    from stockanalyzer.data.schema import Timeframe
    out = {**hist, "market_i5": load(manifest["market"])["i5"]}
    link = manifest["links"][ticker]["link"]
    if link:
        source = load(link["underlying"])
        out["market_sign"] = -1 if link["leverage"] < 0 else 1
        out["ref"] = dict(ticker=link["underlying"], leverage=link["leverage"], i5=source["i5"],
                          daily=source["daily"].get("2Y", source["daily"][Timeframe.Y1]),
                          sector=source.get("sector"))
    return out


def freeze_inputs(manifest: dict, hist_dir: Path, start: str, end: str) -> None:
    """Add the data hashes, the expected sessions and every unusable bar to ``manifest``."""
    from stockanalyzer.data import schedule
    links = manifest["links"]
    symbols = {*links, manifest["market"], *(x["link"]["underlying"] for x in links.values() if x["link"])}
    manifest["data"] = {t: hashlib.sha256((hist_dir / f"{t}.pkl").read_bytes()).hexdigest()
                        for t in sorted(symbols)}

    def load(t):
        return pickle.loads(frozen_bars(hist_dir, t, manifest))
    manifest["inputs"], sessions = {}, set()
    for t in links:
        expected, problems = schedule.inspect_window(with_context(load(t), t, manifest, load), start, end)
        manifest["inputs"][t] = problems
        sessions.add(tuple(str(d.date()) for d in expected))
    (days,) = sessions
    manifest["sessions"] = list(days)


def usable_days(manifest: dict, ticker: str) -> list[str]:
    """The sessions both sides replay for this ticker. A session with a missing, untraded or
    impossible bar in the instrument or a reference input is left out of both, decided from
    the bars alone before any trade is known, and counted in the report."""
    bad = {p["day"] for p in manifest["inputs"][ticker]}
    return [d for d in manifest["sessions"] if d not in bad]


def input_problems(manifest: dict) -> list[str]:
    """One line per ticker with unusable sessions, by kind of problem."""
    out = []
    for ticker, found in manifest["inputs"].items():
        kinds = defaultdict(list)
        for p in found:
            kinds[f"{p['frame']} {p['kind']}"].append(f"{p['day']} ({p['bars']})")
        if kinds:
            out.append(f"{ticker}: {len(usable_days(manifest, ticker))} of {len(manifest['sessions'])} "
                       "sessions used. " + "; ".join(f"{k} on {', '.join(v)}" for k, v in kinds.items()))
    return out


def live_roster(tree: Path) -> list[str]:
    """The bots this tree trades live, in the order its code lists them. Research variants
    and candidates are not in it."""
    sys.path.insert(0, str(tree.resolve()))
    from stockanalyzer import replay
    names = [name for name, _ in replay.GAP_BOTS]
    names += [cfg.name for cfg in replay.reversal.REVERSAL_VARIANTS]
    try:
        from stockanalyzer import setup_bots
        names += setup_bots.bot_names()
    except ImportError:
        pass
    names += [b.name for b in getattr(getattr(replay, "scored_bots", None), "BOTS", ())]
    return list(dict.fromkeys(names))


def _epoch(day: str, clock: str) -> float:
    import pandas as pd
    return pd.Timestamp(f"{day} {clock}", tz="America/New_York").timestamp()


# Live, these act on the bar still forming; the replay only knows finished bars. Their
# replayed trades are not the app's (docs/replay-parity.md).
FORMING_BAR_BOTS = economics.FORMING_BAR_BOTS


def router_screen(rows, strategies):
    """Isolated first signals under the router defaults, without claiming broker fills."""
    from stockanalyzer.brokers.base import round_price
    from stockanalyzer.brokers.config import RouterSettings
    from stockanalyzer.brokers.router import plan_qty
    limits, costs = RouterSettings(), _costs()
    totals, eligible = Counter(), Counter()
    for row in rows:
        for t in row["trades"]:
            if t["trader"] not in strategies or t.get("later"):
                continue
            totals["candidates"] += 1
            entry, stop, target = (round_price(t[k]) for k in ("entry", "stop", "target"))
            qty = plan_qty(t.get("stake", limits.max_order_usd), entry, limits.max_order_usd)
            if qty < 1:
                totals["no_share"] += 1
                continue
            check = costs.entry_check(entry, stop, target, qty * entry)
            if not check.ok:
                totals["geometry_or_cost"] += 1
            elif check.net_risk + qty * stop * limits.gap_stress > limits.daily_loss_limit_usd:
                totals["risk"] += 1
            else:
                eligible[t["trader"]] += 1
    return {"cap": limits.max_order_usd, "budget": limits.daily_loss_limit_usd,
            "gap_stress": limits.gap_stress, "by_bot": dict(eligible),
            "eligible": sum(eligible.values()), **{k: totals[k] for k in
            ("candidates", "no_share", "geometry_or_cost", "risk")}}


def account_views(rows, links, cash, monthly_data=None, strategies=(), later=False) -> dict:
    """The account with every live bot, and ``finished_bars``: only those the replay trades
    like the app does."""
    rows = list(rows)
    view = shared_account(rows, links, cash, monthly_data, strategies, later)
    sure = [s for s in strategies if not s.startswith(FORMING_BAR_BOTS)]
    return {**view, "finished_bars": shared_account(rows, links, cash, monthly_data, sure, later),
            "router_screen": router_screen(rows, sure)}


def render_account(account: dict, manifest: str, replayed: int, days: int) -> str:
    out = ["## Shared simulated account", "",
           f"Live bots only, whole shares, settled cash. Frozen before any outcome in `{manifest}`.", "",
           "Read **finished-bar bots** first. The gap and reversal bots act on an unfinished bar when "
           "live, so what they earn here is not what the app would have earned (`docs/replay-parity.md`)."]
    if replayed < days:
        out += ["", f"**All live bots is not a result yet:** the gap and reversal bots were replayed on {replayed} "
                f"of {days} ticker-days, chosen for their large moves. Use `--all-days`."]
    out += ["", "| Side | Bots | Net $ | Closing drawdown $ | Fills | Refused | Why | Too small | Later signals taken "
            "| Next signal unknown |", "|---|---|---:|---:|---:|---:|---|---:|---:|---:|"]
    for side, whole in account.items():
        for name, v in (("finished-bar bots", whole["finished_bars"]), ("all live bots", whole)):
            why = ", ".join(f"{k} {n}" for k, n in sorted(v["reasons"].items())) or "none"
            out.append(f"| {side} | {name} | {v['net_usd']:+.2f} | {v['drawdown']:.2f} | {v['accepted']} | {v['refused']} "
                       f"| {why} | {v['too_small']} | {v['later_taken']} | {v['later_unknown']} |")
        if whole["data_cost_usd"] is not None:
            out.append(f"| {side} | all, after data subscription | {whole['net_after_data_usd']:+.2f} | | | | | | | |")
    out += ["", "The simulated account uses each bot's stake. The following separate check applies the "
            "router defaults to first signals from finished-bar bots, each with a fresh loss budget. "
            "It excludes cash competition, earlier losses and order execution.", ""]
    for side, whole in account.items():
        if screen := whole.get("router_screen"):
            out.append(f"- {side} at ${screen['cap']:g} per order and ${screen['budget']:g} loss budget, "
                       f"{screen['eligible']} of {screen['candidates']} eligible. "
                       f"No share {screen['no_share']}, geometry or costs {screen['geometry_or_cost']}, "
                       f"risk {screen['risk']}.")
    cash = {f"${v['cash']:,.0f}" for v in account.values()}
    return "\n".join([*out, "", f"Starting cash {', '.join(sorted(cash))}. Too small: under one share, or not "
                      "worth the fee."]) + "\n"


def shared_account(rows, links, cash, monthly_data=None, strategies=None, later=False):
    """What ONE cash account would have made of the live bots' orders (``economics.allocate``):
    whole shares, settled cash, one position per symbol and underlying. ``strategies``: the
    frozen list; its order is the last tie-break. ``later``: a bot refused by the account may
    take its next signal of that day."""
    from stockanalyzer.data.schedule import settles
    from stockanalyzer.etf_links import related_held
    costs, rank = _costs(), {name: n for n, name in enumerate(strategies or ())}
    orders, too_small = [], 0
    for row in rows:
        for t in row["trades"] + (row.get("later") or [] if later else []):
            if strategies is not None and t["trader"] not in rank:
                continue
            end = t["out"] or t.get("held_until")
            if not end or not t.get("in") or t["in"] > end:
                raise ValueError("missing or invalid order timing")
            sized = economics.whole_shares({**t, "stake": t.get("stake") or t["shares"] * t["entry"]}, costs)
            if sized is None:
                too_small += not t.get("later")
                continue
            orders.append({**sized, "ticker": row["ticker"], "day": row["day"], "rank": rank.get(t["trader"], 0),
                           "in_ts": _epoch(row["day"], t["in"]), "out_ts": _epoch(row["day"], end)})
    economics.allocate(orders, links, cash, related_held, settles)
    accepted = [t for t in orders if not t["refused"]]
    refused = [t for t in orders if t["refused"] and not t.get("later")]
    days = {row["day"]: 0.0 for row in rows}
    for t in accepted:
        days[t["day"]] += t["net_usd"]
    equity = peak = drawdown = 0.0
    for day in sorted(days):
        equity += days[day]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    months = sorted({day[:7] for day in days})
    data_cost = None if monthly_data is None else len(months) * monthly_data
    return {"cash": cash, "net_usd": equity, "drawdown": drawdown, "by_day": days,
            "data_cost_usd": data_cost, "net_after_data_usd": None if data_cost is None else equity - data_cost,
            "accepted": len(accepted), "refused": len(refused), "too_small": too_small,
            "reasons": dict(Counter(t["refused"].split(" with ")[0].split(" holds ")[0] for t in refused)),
            "later_taken": sum(bool(t.get("later")) for t in accepted),
            # Only a setup lists its later signals, so for these the next chance is unknown.
            "later_unknown": sum(not later or t.get("family") != "setups" for t in refused)}


def portfolio_worker(tree: Path, rows_file: Path, names_file: Path, out: Path) -> None:
    """Apply the tree's own linked-ticker rule across tickers, day by day.

    Each ticker-day replays in its own practice book, so a position on SNXX can never
    block one on SNDQ there. A tree whose ``stockanalyzer.etf_links`` has
    ``blocked_trades`` refuses those trades here; an older tree passes rows through."""
    sys.path.insert(0, str(tree.resolve()))
    rows = json.loads(rows_file.read_text(encoding="utf-8"))
    names = read_manifest(names_file)["links"]
    try:
        from stockanalyzer import etf_links
        rule = etf_links.blocked_trades
    except (ImportError, AttributeError):
        out.write_text(json.dumps({"rows": rows, "applied": False}), encoding="utf-8")
        return
    links = [etf_links.EtfLink(**v["link"]) for v in names.values() if v["link"]]
    by_day = defaultdict(list)
    for r in rows:
        for t in r.get("trades") or []:
            by_day[r["day"]].append((r, t))
    refused = []
    for day, items in by_day.items():
        flat = [{**t, "ticker": r["ticker"], "out": t["out"] or t.get("held_until")}
                for r, t in items]
        for i in rule(flat, links):
            r, t = items[i]
            r["trades"].remove(t)
            refused.append({**flat[i], "day": day})
    out.write_text(json.dumps({
        "rows": rows, "applied": True, "refused": refused,
        "links": [f"{lk.etf}→{lk.underlying} {lk.leverage:+g}×" for lk in links]},
        default=str), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Comparison.
# --------------------------------------------------------------------------- #
def _tkey(t: dict) -> tuple:
    return (t["trader"], t["setup"], t["in"], t["out"], t["entry"], t["exit"], t["r"],
            *(t.get(k) for k in ("stop", "target", "stake", "shares", "fee_usd",
                                 "raw_exit", "held_until", "managed", "net_usd", "why", "exposure")))


def _costs():
    """``stockanalyzer.costs`` from the repository this script lives in (the driver
    runs with ``-I``-free imports; the workers never call this)."""
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from stockanalyzer import costs
    return costs


def trade_basis(t: dict) -> tuple[float | None, float | None]:
    """R after the fee and the drag, and the gross price change in %. A NORMALIZED basis:
    both trees are priced with this repository's costs, whatever they booked themselves.
    Legacy rows without stops are uncostable."""
    entry, stop = t.get("entry"), t.get("stop")
    if "net_usd" in t:
        return t["r"], (t["raw_exit"] / entry - 1) * 100
    if stop is None or not entry:
        return None, None
    risk = float(entry) - float(stop)
    if risk <= 0:
        return None, None
    if t.get("family") == "setups":
        gross = t.get("gross_r")
    else:
        # A legacy exit may be spread-adjusted. Never infer a cost rebate.
        gross = t.get("r")
    if gross is None:
        return None, None
    costs = _costs()
    net = costs.net_r(float(entry), float(stop), float(gross), t.get("stake") or costs.STAKE_USD)
    return net, float(gross) * risk / float(entry) * 100


def per_bot(rows: dict) -> dict:
    """{bot or setup variant: n, wins, r, days, win_pct, avg_r, family, plus the
    common cost basis (r_cost, n_cost) and the account view (gross_pcts, drag_pcts)}."""
    costs = _costs()
    c = defaultdict(lambda: {"n": 0, "r": 0.0, "wins": 0, "days": set(), "family": "",
                             "r_cost": 0.0, "n_cost": 0, "gross_pcts": [], "drag_pcts": [], "prices": []})
    for (tk, day), r in rows.items():
        for t in r.get("trades") or []:
            b = c[t["trader"]]
            b["n"] += 1
            b["r"] += t["r"] or 0.0
            b["wins"] += (t["r"] or 0) > 0
            b["days"].add(day)
            b["family"] = t.get("family", "")
            rc, gp = trade_basis(t)
            if rc is not None:
                b["r_cost"] += rc
                b["n_cost"] += 1
                b["prices"].append(t["entry"])
                b["gross_pcts"].append(gp)
                b["drag_pcts"].append(costs.drag_pct(t["entry"]))
    out = {}
    for bot, b in c.items():
        out[bot] = {"n": b["n"], "wins": b["wins"], "r": round(b["r"], 2),
                    "days": len(b["days"]), "family": b["family"],
                    "win_pct": round(b["wins"] / b["n"] * 100, 1) if b["n"] else None,
                    "avg_r": round(b["r"] / b["n"], 3) if b["n"] else None,
                    "r_cost": round(b["r_cost"], 2), "n_cost": b["n_cost"],
                    "prices": b["prices"],
                    "gross_pcts": b["gross_pcts"],
                    "drag_pcts": [round(x, 4) for x in b["drag_pcts"]]}
    return out


def compare(base: dict, change: dict, raw_change: dict | None = None) -> dict:
    """``base``/``change``: {(ticker, day): row}, after the linked-ticker step.
    ``raw_change``: the change side before it (every entry), for the paired test;
    defaults to ``change``. Trades may carry ``shock`` (see ``mark_shocks``)."""
    diff_days, signal_only, errors = [], [], []
    if not base or not change:
        errors.append(("coverage", "available" if base else "empty", "available" if change else "empty"))
    changed_bots: set[str] = set()
    for k in sorted(set(base) | set(change)):
        a, b = base.get(k, {}), change.get(k, {})
        if k not in base or k not in change or a.get("replayed") != b.get("replayed"):
            errors.append((k, "unequal coverage", "unequal coverage"))
        if a.get("parity") or b.get("parity"):
            errors.append((k, a.get("parity"), b.get("parity")))
        if a.get("error") or b.get("error"):
            errors.append((k, a.get("error"), b.get("error")))
        ta = Counter(_tkey(t) for t in a.get("trades") or [])
        tb = Counter(_tkey(t) for t in b.get("trades") or [])
        if ta != tb:
            only_a, only_b = list((ta - tb).elements()), list((tb - ta).elements())
            changed_bots |= {t[0] for t in only_a + only_b}
            diff_days.append({"key": k,
                              "r": (round(sum(t["r"] or 0 for t in a.get("trades") or []), 2),
                                    round(sum(t["r"] or 0 for t in b.get("trades") or []), 2)),
                              "base_only": only_a, "change_only": only_b})
        elif (a.get("signals") or []) != (b.get("signals") or []):
            signal_only.append({"key": k})
    pa, pb = per_bot(base), per_bot(change)
    existing = set(pa)
    added = sorted(set(pb) - existing)
    # the book is what the base already trades; an added variant is judged on its own
    book = tuple({"n": sum(p[b]["n"] for b in existing if b in p),
                  "wins": sum(p[b]["wins"] for b in existing if b in p),
                  "r": round(sum(p[b]["r"] for b in existing if b in p), 2)}
                 for p in (pa, pb))
    regs, noise = regressions(pa, pb, changed_bots, book, base, change)
    return {"economics": economics.evidence(base, change),
            "exposures": economics.evidence(base, change, by_exposure=True),
            "days": len(set(base) | set(change)), "keys": sorted(set(base) | set(change)),
            "diff_days": diff_days,
            "signal_only": signal_only, "errors": errors, "changed_bots": sorted(changed_bots),
            "bots": (pa, pb), "book": book, "regressions": regs, "noise": noise,
            "added": {b: own_view(change, b) for b in added},
            "paired": paired_exits(raw_change if raw_change is not None else change,
                                   added, existing & set(pb)),
            "exceptional": exceptional_days(base, change, existing),
            "shocks": shock_list(base, raw_change if raw_change is not None else change)}


def _win(x: dict) -> float | None:
    return x["wins"] / x["n"] * 100 if x and x.get("n") else None


# --------------------------------------------------------------------------- #
# Noise: shock trades and exceptional days.
# --------------------------------------------------------------------------- #
def _swings(sess):
    """(regular-hours bars, swing % of each ``SHOCK_BARS``-bar window ending there)."""
    reg = sess.between_time("09:30", "15:55") if len(sess) else sess
    swing = ((reg["high"].rolling(SHOCK_BARS).max() - reg["low"].rolling(SHOCK_BARS).min())
             / reg["open"].shift(SHOCK_BARS - 1) * 100)
    return reg, swing


def shock_windows(sess, typical: dict | None = None) -> list[tuple[str, str, float]]:
    """(first bar, last bar, swing %) of every ``SHOCK_BARS``-bar window of one
    session's regular hours whose high-to-low swing is at least ``SHOCK_PCT`` % of
    the window's open and ``SHOCK_X`` × what is normal for it. ``typical``:
    {end-bar clock: median swing % at that clock over earlier sessions}, so the open's
    usual churn is not a shock; a clock without history falls back to the session's
    median bar range."""
    reg, swing = _swings(sess)
    if len(reg) < SHOCK_BARS:
        return []
    med = float(((reg["high"] - reg["low"]) / reg["open"] * 100).median())
    out = []
    for k in range(SHOCK_BARS - 1, len(reg)):
        s = float(swing.iloc[k])
        clock = f"{reg.index[k]:%H:%M}"
        norm = (typical or {}).get(clock)
        norm = med if norm is None or norm != norm else norm
        if s >= SHOCK_PCT and s >= SHOCK_X * norm:
            out.append((f"{reg.index[k - SHOCK_BARS + 1]:%H:%M}", clock, round(s, 2)))
    return out


def mark_shocks(rows: dict, frames: dict, lookback: int = 20) -> int:
    """Set ``shock`` (the swing %) on every trade that held through a shock window:
    the window's last bar at or after the entry bar and its first bar at or before
    the exit bar. ``frames``: {ticker: 5-min ET frame}; what is normal at each clock
    is the median of the previous ``lookback`` sessions. Returns the count marked."""
    import pandas as pd
    sessions: dict = {}
    n = 0
    for (tk, day), r in rows.items():
        if not r.get("trades") or frames.get(tk) is None:
            continue
        if tk not in sessions:
            f = frames[tk]
            days = {d: g for d, g in f.groupby(f.index.strftime("%Y-%m-%d"))}
            table = pd.DataFrame({d: {f"{t:%H:%M}": v for t, v in _swings(g)[1].items()}
                                  for d, g in days.items()}).T.sort_index()
            sessions[tk] = (days, table)
        days, table = sessions[tk]
        prev = table[table.index < day].tail(lookback)
        typical = prev.median().to_dict() if len(prev) else None
        wins = shock_windows(days.get(day, frames[tk].iloc[:0]), typical)
        for t in r["trades"]:
            t_out = t.get("out") or t.get("held_until") or "16:00"
            hit = [w[2] for w in wins if w[1] >= t["in"] and w[0] <= t_out]
            if hit:
                t["shock"] = max(hit)
                n += 1
    return n


def load_frames(hist_dir: Path, tickers) -> dict:
    """{ticker: 5-min frame} from the fetch both trees replayed. The pickles hold
    ``stockanalyzer`` types (timeframe keys), so this repository's package must import."""
    _costs()                                       # puts this repository on sys.path
    out = {}
    for tk in tickers:
        p = hist_dir / f"{tk}.pkl"
        if p.exists():
            out[tk] = pickle.loads(p.read_bytes())["i5"]
    return out


def _shock_keys(bots, *sides) -> set:
    """(ticker, day) where any of ``bots`` held through a shock, on either side: the
    comparison leaves that ticker-day out on both sides, so a flush that stopped the
    change's trade does not count against it while the base keeps its trade."""
    return {k for rows in sides for k, r in rows.items()
            if any(t["trader"] in bots and t.get("shock") for t in r.get("trades") or [])}


def _r_by_date(rows: dict, bots, skip_shock=False, skip_keys=frozenset()) -> dict:
    out: dict = defaultdict(float)
    for k, r in rows.items():
        if k in skip_keys:
            continue
        for t in r.get("trades") or []:
            if t["trader"] in bots and not (skip_shock and t.get("shock")):
                out[k[1]] += t["r"] or 0.0
    return out


def _stats(rows: dict, bots, skip_shock=False, skip_day=None, skip_keys=frozenset()) -> dict:
    n = wins = 0
    r_sum = 0.0
    for k, r in rows.items():
        if k[1] == skip_day or k in skip_keys:
            continue
        for t in r.get("trades") or []:
            if t["trader"] in bots and not (skip_shock and t.get("shock")):
                n += 1
                wins += (t["r"] or 0) > 0
                r_sum += t["r"] or 0.0
    return {"n": n, "wins": wins, "r": round(r_sum, 2)}


def noise_check(base_rows: dict, change_rows: dict, bots) -> dict:
    """The change's Δ net R for ``bots`` once shock trades are left out on both
    sides (the whole ticker-day, see ``_shock_keys``), and then once its single
    worst date is dropped too (``robust``). A date
    is only exceptional among others: with fewer than ``NOISE_MIN_DATES`` changed
    dates nothing is dropped."""
    sk = _shock_keys(bots, base_rows, change_rows)
    a = _r_by_date(base_rows, bots, skip_keys=sk)
    b = _r_by_date(change_rows, bots, skip_keys=sk)
    d = {k: b.get(k, 0.0) - a.get(k, 0.0) for k in set(a) | set(b)}
    d = {k: v for k, v in d.items() if abs(v) > _EPS}
    worst = min(d, key=d.get) if len(d) >= NOISE_MIN_DATES else None
    no_shock = sum(d.values())
    robust = no_shock - (d[worst] if worst is not None and d[worst] < 0 else 0.0)
    wa = _stats(base_rows, bots, skip_day=worst, skip_keys=sk)
    wb = _stats(change_rows, bots, skip_day=worst, skip_keys=sk)
    return {"no_shock": round(no_shock, 2), "robust": round(robust, 2),
            "shock_days": len(sk),
            "worst_day": worst, "worst": round(d.get(worst, 0.0), 2),
            "changed_dates": len(d), "win_robust": (_win(wa), _win(wb))}


def _noise_note(nc: dict) -> str:
    if nc["worst_day"] is None:
        return (f"without shock trades Δ {nc['no_shock']:+.2f}; {nc['changed_dates']} "
                f"changed dates, too few to call one exceptional")
    return (f"without shock trades Δ {nc['no_shock']:+.2f}, and without the worst date "
            f"({nc['worst_day']}, {nc['worst']:+.2f}) Δ {nc['robust']:+.2f}; "
            f"{nc['changed_dates']} changed dates")


def regressions(base: dict, change: dict, changed_bots: set[str], book: tuple,
                base_rows: dict | None = None, change_rows: dict | None = None
                ) -> tuple[list[str], list[str]]:
    """The owner's rule (net R and win %) on the existing book, each drop put through
    the noise check. Returns (regressions, noise-driven drops to review): one
    plain-English line each. Without rows every drop is a regression."""
    regs, noise = [], []

    def judge(line: str, bots, kind: str) -> None:
        if base_rows is None or change_rows is None:
            regs.append(line)
            return
        nc = noise_check(base_rows, change_rows, bots)
        if kind == "r":
            survives = nc["robust"] < -_EPS
        else:
            wa, wb = nc["win_robust"]
            survives = wa is not None and wb is not None and wb < wa - WIN_PCT_DROP
        (regs if survives else noise).append(
            f"{line} ({_noise_note(nc)}" + ("" if survives else
                                           ": review required, retain the full sample") + ")")

    if book[1]["r"] < book[0]["r"] - _EPS:
        judge(f"existing-book net R fell {book[0]['r']:+.2f} → {book[1]['r']:+.2f}",
              set(base), "r")
    for bot in sorted(set(base) & set(change) & set(changed_bots)):
        a, b = base[bot], change[bot]
        if b["r"] < a["r"] - _EPS:
            judge(f"`{bot}` net R fell {a['r']:+.2f} → {b['r']:+.2f}", {bot}, "r")
        wa, wb = _win(a), _win(b)
        if wa is not None and wb is not None and wb < wa - WIN_PCT_DROP:
            judge(f"`{bot}` win % fell {wa:.0f}% → {wb:.0f}% (more than "
                  f"{WIN_PCT_DROP:g} points)", {bot}, "win")
    # A bot or setup that no longer trades is judged by the existing-book line above:
    # dropping a winner lowers the book (FAIL), dropping a loser raises it (progress).
    return regs, noise


def own_view(rows: dict, bot: str) -> dict:
    """An added bot/setup on its own: net R, then without shock trades, without its
    best date and without its worst date."""
    by = _r_by_date(rows, {bot})
    s = _stats(rows, {bot})
    best = max(by, key=by.get) if by else None
    worst = min(by, key=by.get) if by else None
    return {**s, "win_pct": _win(s), "no_shock": _stats(rows, {bot}, skip_shock=True)["r"],
            "shocks": s["n"] - _stats(rows, {bot}, skip_shock=True)["n"],
            "best_day": best, "best": round(by.get(best, 0.0), 2),
            "no_best": round(s["r"] - by.get(best, 0.0), 2),
            "worst_day": worst, "worst": round(by.get(worst, 0.0), 2),
            "no_worst": round(s["r"] - by.get(worst, 0.0), 2)}


def paired_stats(pairs: list[tuple[str, float, bool]]) -> dict:
    """``pairs``: (date, Δ R, shock). Clustered by date: the date is the unit of
    noise (tickers on one underlying, and the market, move together)."""
    import random
    import statistics
    by: dict = defaultdict(float)
    for d, x, _ in pairs:
        by[d] += x
    dates = sorted(by)
    v = [by[d] for d in dates]
    total = sum(v)
    t = None
    if len(v) >= 2 and statistics.stdev(v) > _EPS:
        t = statistics.mean(v) / (statistics.stdev(v) / len(v) ** 0.5)
    rng = random.Random(0)
    p = None
    if v:
        hits = sum(abs(sum(x if rng.random() < .5 else -x for x in v)) >= abs(total) - _EPS
                   for _ in range(FLIPS))
        p = (hits + 1) / (FLIPS + 1)
    half = len(dates) // 2
    best = max(by, key=by.get) if by else None
    worst = min(by, key=by.get) if by else None
    no_shock = sum(x for _, x, s in pairs if not s)
    views = {"half1": round(sum(v[:half]), 2), "half2": round(sum(v[half:]), 2),
             "no_best": round(total - by.get(best, 0.0), 2),
             "no_worst": round(total - by.get(worst, 0.0), 2),
             "no_shock": round(no_shock, 2)}
    robust = list(views.values())
    supported = len(v) >= 20 and p is not None and p < .05
    if supported and t is not None and t >= T_SIGNIFICANT and all(x > 0 for x in robust):
        reading = "better"
    elif supported and t is not None and t <= -T_SIGNIFICANT and all(x < 0 for x in robust):
        reading = "worse"
    else:
        reading = "no measured difference"
    return {"pairs": len(pairs), "dates": len(v), "delta": round(total, 2),
            "mean": round(total / len(pairs), 3) if pairs else None,
            "t": None if t is None else round(t, 2), "p": p,
            "best_day": best, "best": round(by.get(best, 0.0), 2),
            "worst_day": worst, "worst": round(by.get(worst, 0.0), 2),
            "shock_pairs": sum(s for *_, s in pairs), **views, "reading": reading}


def paired_exits(rows: dict, added, existing) -> list[dict]:
    """Each added variant against its declared exact control
    (same ticker, day, setup, entry clock, entry and stop): Δ = added R − control R."""
    keyed: dict = defaultdict(dict)
    for (tk, day), r in rows.items():
        for t in r.get("trades") or []:
            k = (tk, day, t.get("setup"), t["in"], round(float(t["entry"] or 0), 4),
                 t.get("stop"), t.get("shares"), t.get("stake"))
            keyed[k][t["trader"]] = t
    out = []
    for v in sorted(added):
        shared = Counter(c for tr in keyed.values() if v in tr for c in tr
                         if c != v and c in existing)
        if not shared:
            continue
        # Controls must be declared before observing the test.
        parents = {tr[v]["parent"] for tr in keyed.values() if v in tr and tr[v].get("parent")}
        candidates = parents
        if len(candidates) != 1 or not candidates.issubset(shared):
            continue
        ctrl = next(iter(candidates))
        pairs = [(k[1], (tr[v]["r"] or 0.0) - (tr[ctrl]["r"] or 0.0),
                  bool(tr[v].get("shock") or tr[ctrl].get("shock")))
                 for k, tr in keyed.items() if v in tr and ctrl in tr]
        own = sum(1 for tr in keyed.values() if v in tr)
        out.append({"variant": v, "control": ctrl, "own_trades": own,
                    **paired_stats(pairs)})
    return out


def exceptional_days(base: dict, change: dict, existing, top: int = 5) -> list[dict]:
    """The dates that move the existing book most (Δ net R), largest first."""
    a, b = _r_by_date(base, existing), _r_by_date(change, existing)
    d = {k: round(b.get(k, 0.0) - a.get(k, 0.0), 2) for k in set(a) | set(b)}
    d = {k: v for k, v in d.items() if abs(v) > _EPS}
    return [{"day": k, "delta": d[k]} for k in sorted(d, key=lambda k: -abs(d[k]))[:top]]


def shock_list(base: dict, change: dict) -> list[dict]:
    """Every shock trade, change side first (every entry, refused ones too), then
    base-only, for the report."""
    out, seen = [], set()
    for side, rows in (("change", change), ("base", base)):
        for (tk, day), r in sorted(rows.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            for t in r.get("trades") or []:
                key = (tk, day, t["trader"], t["in"])
                if t.get("shock") and key not in seen:
                    seen.add(key)
                    out.append({"side": side, "ticker": tk, "day": day, "trader": t["trader"],
                                "in": t["in"], "swing": t["shock"], "r": t["r"]})
    return out


def _pct(x) -> str:
    return "–" if x is None else f"{x:.0f}%"


def render_costs(pa: dict, pb: dict) -> list[str]:
    """Two report-only tables: every bot and setup on one cost basis (R), and what the
    average trade leaves on a fixed stake after drag and the fixed fee (account view)."""
    costs = _costs()
    zero = {"r_cost": 0.0, "n_cost": 0, "gross_pcts": [], "drag_pcts": [], "prices": [], "family": ""}
    bots = sorted(set(pa) | set(pb), key=lambda b: ((pa.get(b) or pb.get(b))["family"], b))
    out = ["## Economics cross-check", "",
           f"Round trip = max(${costs.PER_SHARE:.2f}/share, {costs.BPS:g} bps of price), "
           "plus the recorded round-trip fee. Normalized comparison: base and change are both "
           "repriced from their raw fills with these costs, whatever each tree booked.", "",
           "| Bot / setup | Trades costed | Net R after cost (base → change) | Δ |",
           "|---|---|---|---|"]
    for bot in bots:
        x, y = pa.get(bot, zero), pb.get(bot, zero)
        out.append(f"| `{bot}` | {x['n_cost']} → {y['n_cost']} | {x['r_cost']:+.2f} → "
                   f"{y['r_cost']:+.2f} | {y['r_cost'] - x['r_cost']:+.2f} |")
    sb, sc = (round(sum(p[b]["r_cost"] for b in p), 2) for p in (pa, pb))
    out.append(f"| **Whole book** | | **{sb:+.2f} → {sc:+.2f}** | **{sc - sb:+.2f}** |")
    stakes = costs.ACCOUNT_STAKES
    out += ["", f"### Account view (change side): ${costs.ACCOUNT_FEE:.0f} minimum round-trip fee "
            "and the drag above, on a fixed stake", "",
            "| Bot / setup | Trades | Avg gross % | Avg drag % | " + " | ".join(f"${s:.0f} net/trade"
                                                         for s in stakes)
            + " | Break-even stake |",
            "|---|---|---|---|" + "---|" * len(stakes) + "---|"]
    for bot in bots:
        b = pb.get(bot) or zero
        v = costs.account_view(zip(b["gross_pcts"], b["drag_pcts"]), prices=b.get("prices"))
        if not v["n"]:
            continue
        be = v["breakeven_stake"]
        out.append(f"| `{bot}` | {v['n']} | {v['avg_gross_pct']:+.3f} | "
                   f"{v['avg_drag_pct']:.3f} | "
                   + " | ".join(f"{v['net'][s]:+.2f}" for s in stakes)
                   + f" | {'never' if be == float('inf') else f'${be:,.0f}'} |")
    return out + [""]


def _f(x, fmt="+.2f") -> str:
    return "–" if x is None else format(x, fmt)


def render_added(cmp: dict) -> list[str]:
    """Added bots and setups on their own, and paired against their control."""
    added, paired = cmp.get("added") or {}, cmp.get("paired") or []
    if not added:
        return []
    out = ["## Added bots and setups (judged on their own, not against the book)", "",
           "| Added | Trades | Win % | Net R | Shock trades | Without them | Best date "
           "| Without it | Worst date | Without it |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for b, v in added.items():
        out.append(f"| `{b}` | {v['n']} | {_pct(v['win_pct'])} | {v['r']:+.2f} | {v['shocks']} "
                   f"| {v['no_shock']:+.2f} | {v['best_day']} ({v['best']:+.2f}) | "
                   f"{v['no_best']:+.2f} | {v['worst_day']} ({v['worst']:+.2f}) | "
                   f"{v['no_worst']:+.2f} |")
    if paired:
        out += ["", "### Paired: added minus its control on the same entries", "",
                f"Same ticker, day, setup, entry clock, entry and stop; every entry, before "
                f"the linked-ticker step. Clustered by date: `t` and a sign-flip `p` "
                f"({FLIPS} draws). Reading \"better\"/\"worse\" needs |t| ≥ "
                f"{T_SIGNIFICANT:g} plus ≥20 dates, p < .05 and the same sign in both halves, without the best "
                f"date, without the worst date and without shock pairs.", "",
                "| Added | Control | Pairs / dates | Δ R | Δ / pair | t | p | Halves "
                "| Without best date | Without worst date | Without shock pairs | Reading |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for x in paired:
            out.append(f"| `{x['variant']}` | `{x['control']}` | {x['pairs']} / {x['dates']} | "
                       f"{x['delta']:+.2f} | {_f(x['mean'], '+.3f')} | {_f(x['t'])} | "
                       f"{_f(x['p'], '.2f')} | {x['half1']:+.2f} / {x['half2']:+.2f} | "
                       f"{x['no_best']:+.2f} ({x['best_day']}) | {x['no_worst']:+.2f} "
                       f"({x['worst_day']}) | {x['no_shock']:+.2f} ({x['shock_pairs']}) | "
                       f"**{x['reading']}** |")
    return out + [""]


def render_noise(cmp: dict) -> list[str]:
    """The dates that move the existing book most, and every shock trade."""
    ex, shocks = cmp.get("exceptional") or [], cmp.get("shocks") or []
    out = ["## Noise: exceptional days and shock trades", "",
           f"Shock trade: held through a 10-minute swing of ≥ {SHOCK_PCT:g} % of price "
           f"and ≥ {SHOCK_X:g}× the usual swing at that clock (median of the previous 20 "
           "sessions), either direction: a sudden flush through the stop or a spike that "
           "makes the whole result.", ""]
    out.append("Dates that move the existing book most (Δ net R): "
               + (", ".join(f"{d['day']} {d['delta']:+.2f}" for d in ex) if ex else "none")
               + ".")
    if shocks:
        out += ["", "| Side | Day | Ticker | Bot / setup | In | Swing % | R |",
                "|---|---|---|---|---|---|---|"]
        for s in shocks[:30]:
            out.append(f"| {s['side']} | {s['day']} | {s['ticker']} | `{s['trader']}` | "
                       f"{s['in']} | {s['swing']:.1f} | {_f(s['r'])} |")
        if len(shocks) > 30:
            out.append(f"| … | {len(shocks) - 30} more | | | | | |")
    else:
        out.append("No shock trades.")
    return out + [""]


def render(cmp: dict, ctx: dict) -> str:
    regs, noise = cmp["regressions"], cmp.get("noise") or []
    if regs:
        verdict = "REGRESSION: review legacy R or win-rate trigger against net dollars"
    elif noise:
        verdict = "HOLD: full-sample decline, inspect tails"
    elif cmp["signal_only"] and not cmp["diff_days"]:
        verdict = "SIGNALS DIFFER, trades unchanged"
    elif cmp["diff_days"]:
        verdict = "TRADES DIFFER, review dollar results and sample size"
    else:
        verdict = "NO TRADE DIFFERENCE on these real days"
    (ba, bb) = cmp["book"]
    out = [f"# Replay A/B: **{verdict}**", "",
           f"Base `{ctx['base']}` vs `{ctx['change']}`. Mode `{ctx['mode']}`: "
           f"{', '.join(ctx['tickers'])}. Days {ctx['start']} → {ctx['end']} "
           f"({cmp['days']} ticker-days, bars fetched {ctx.get('fetched', '?')}). "
           f"Wall time {ctx['wall']}s"
           + (f", cache hits {ctx['cache_hits']}" if ctx.get("cache_hits") else "") + ".",
           *([f"Coverage: {ctx['coverage']}."] if ctx.get("coverage") else []),
           *([f"Setups parity (replay book vs harness, change side): {ctx['parity']}."]
             if ctx.get("parity") else []),
           *([f"Linked tickers ({side}): {p}." for side, p in ctx["portfolio"].items()]
             if ctx.get("portfolio") else []), ""]
    if regs:
        out += ["## Regressions (net R + win % rule, after the noise check)", ""]
        out += [f"- {r}" for r in regs] + [""]
    if noise:
        out += ["## Full-sample drops requiring review", "",
                "These fall on the raw numbers but not once shock trades and the single "
                "worst date are left out. Check the exceptional days below before "
                "acting on them.", ""] + [f"- {r}" for r in noise] + [""]
    if cmp["errors"]:
        out[0] = "# Replay A/B: **INVALID coverage or parity**"
    out += economics.table(cmp.get("economics"))
    out += economics.table(cmp.get("exposures"), "Instrument groups after the linked-ticker filter")
    out += render_added(cmp)
    out += ["## Per bot and setup (base → change)", "",
            "| Bot / setup | Family | Trades | Days | Win % | Avg R | Net R | Δ net R |",
            "|---|---|---|---|---|---|---|---|"]
    pa, pb = cmp["bots"]
    zero = {"n": 0, "wins": 0, "r": 0.0, "days": 0, "win_pct": None, "avg_r": None, "family": ""}
    for bot in sorted(set(pa) | set(pb), key=lambda b: ((pa.get(b) or pb.get(b))["family"], b)):
        x, y = pa.get(bot, zero), pb.get(bot, zero)
        tag = " **(added)**" if bot not in pa else " **(removed)**" if bot not in pb else ""
        fam = x["family"] or y["family"]
        avg = lambda v: "–" if v is None else f"{v:+.2f}"   # noqa: E731
        out.append(f"| `{bot}`{tag} | {fam} | {x['n']} → {y['n']} | {x['days']} → {y['days']} | "
                   f"{_pct(x['win_pct'])} → {_pct(y['win_pct'])} | {avg(x['avg_r'])} → "
                   f"{avg(y['avg_r'])} | {x['r']:+.2f} → {y['r']:+.2f} | {y['r'] - x['r']:+.2f} |")
    out.append(f"| **Existing book** | | {ba['n']} → {bb['n']} | | {_pct(_win(ba))} → "
               f"{_pct(_win(bb))} | | **{ba['r']:+.2f} → {bb['r']:+.2f}** | "
               f"**{bb['r'] - ba['r']:+.2f}** |")
    out += ["", "R uses the modeled round-trip fee and execution drag divided by initial "
            "price risk in dollars. The existing "
            "book leaves out added bots and setups (judged on their own above).", ""]
    out += render_noise(cmp)
    out += render_costs(pa, pb)
    out += ["## Days where trades differ", ""]
    for d in cmp["diff_days"][:40]:
        (tk, day) = d["key"]
        out.append(f"- **{day} {tk}**: R {d['r'][0]:+.2f} → {d['r'][1]:+.2f}")
        for label, ts in (("base only", d["base_only"]), ("change only", d["change_only"])):
            for t in ts:
                out.append(f"  - {label}: `{t[0]}` in {t[2]} out {t[3]} entry {t[4]} "
                           f"exit {t[5]} R {t[6]}")
    if len(cmp["diff_days"]) > 40:
        out.append(f"- … {len(cmp['diff_days']) - 40} more days")
    if not cmp["diff_days"]:
        out.append("None.")
    if cmp["signal_only"]:
        out += ["", f"Signal-only differences (no trade changed): {len(cmp['signal_only'])} days."]
    if cmp["errors"]:
        out += ["", "## Errors", ""] + [f"- {k}: base {a} · change {b}" for k, a, b in cmp["errors"]]
    out += ["", "## Not covered", "",
            "- Swing holding periods and portfolio bots require separate account simulations.",
            "- The live quote path (`pipeline._fallback_quote`): replay takes `prev_close` "
            "from the daily frame.",
            "- Live timing (stream ticks, worker interleaving).",
            "- Linked-ticker rule: applied after the per-ticker replays, in entry order. "
            "A refused trade is only dropped; a later entry the bot might then have made "
            "on that ticker is not simulated. Setup trades are held until the harness's "
            "exit bar (to the close on a tree whose harness has no exit time).",
            "- Sample size: ~60 sessions is a signal to review, not proof (see the "
            "statistical discipline in `CLAUDE.md`)."]
    return "\n".join(out) + "\n"


def exit_code(cmp: dict) -> int:
    if cmp["errors"]:
        return 2
    return 3 if cmp["regressions"] else 1 if cmp["diff_days"] or cmp["signal_only"] else 0


# --------------------------------------------------------------------------- #
# Driver.
# --------------------------------------------------------------------------- #
def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="*", help="override the mode's tickers")
    ap.add_argument("--monthly-data-usd", type=float, help="subscription per calendar month touched")
    ap.add_argument("--cash", type=float, default=10000.0)
    ap.add_argument("--owner", help="load this owner’s stored ETF links for both trees")
    ap.add_argument("--base", help="base ref (required unless --worker)")
    ap.add_argument("--change", help="change ref (default: this working tree)")
    ap.add_argument("--mode", choices=sorted(MODES), default="fast")
    ap.add_argument("--from", dest="start", help="first ET day (default: oldest kept)")
    ap.add_argument("--to", dest="end", help="last ET day (default: yesterday)")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--report", help="also write the markdown report here")
    ap.add_argument("--json", dest="json_out", help="also write the comparison as JSON")
    ap.add_argument("--rows", help="also write the replayed trades of both sides, with their "
                    "manifest, for scripts/account_check.py and the gate's drift check")
    ap.add_argument("--refresh", action="store_true",
                    help="fetch today's bars (default: reuse the newest cached fetch)")
    ap.add_argument("--no-cache", action="store_true", help="replay every day again")
    ap.add_argument("--max-days", type=int, help="ticker-days per ticker the bots replay "
                    "(default: fast and etf 20, full 12; gap days first, then the most active)")
    ap.add_argument("--all-days", action="store_true", help="replay the bots on every day")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--load-only", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--tree", help=argparse.SUPPRESS)
    ap.add_argument("--hist", help=argparse.SUPPRESS)
    ap.add_argument("--cache", help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    ap.add_argument("--portfolio", nargs=2, metavar=("ROWS", "MANIFEST"), help=argparse.SUPPRESS)
    ap.add_argument("--roster", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--manifest", help=argparse.SUPPRESS)
    ap.add_argument("--side", default="change", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    if a.portfolio:
        portfolio_worker(Path(a.tree), Path(a.portfolio[0]), Path(a.portfolio[1]),
                         Path(a.out))
        return 0
    if a.roster:
        Path(a.out).write_text(json.dumps(live_roster(Path(a.tree))), encoding="utf-8")
        return 0
    if a.worker:
        worker(Path(a.tree), Path(a.hist), Path(a.out or os.devnull), a.start, a.end,
               a.tickers[0], a.load_only, Path(a.cache) if a.cache else None,
               a.max_days, Path(a.manifest) if a.manifest else None, a.side)
        return 0
    if not a.base:
        ap.error("--base is required")

    import pandas as pd                            # driver-only dependency
    root = Path(_git("rev-parse", "--show-toplevel", cwd=Path.cwd())).resolve()
    tickers = [t.upper() for t in (a.tickers or MODES[a.mode])]
    end = a.end or (pd.Timestamp(date.today()) - pd.Timedelta(days=1)).date().isoformat()
    start = a.start
    local = root / ".local" / "replay-ab"
    # Reuse the newest cached fetch: the same bars mean cached results stay valid.
    # --refresh fetches today's bars (a new window, so everything replays again).
    fetched = sorted(p for p in (local / "hist").glob("*") if p.is_dir())
    hist = (fetched[-1] if fetched and not a.refresh
            else local / "hist" / date.today().isoformat())
    hist.mkdir(parents=True, exist_ok=True)
    cache = None if a.no_cache else local / "cache"
    max_days = None if a.all_days else (a.max_days or MAX_DAYS[a.mode])

    scratch = Path(tempfile.mkdtemp(prefix="replay-ab-"))
    base_tree = scratch / "base"
    change_tree = scratch / "change" if a.change else root
    me = Path(__file__).resolve()
    t0 = time.time()
    try:
        _git("worktree", "add", "--detach", str(base_tree), a.base, cwd=root)
        if a.change:
            _git("worktree", "add", "--detach", str(change_tree), a.change, cwd=root)

        def run(tree: Path, tk: str, out: Path | None, load_only=False, side="change") -> None:
            cmd = [sys.executable, "-I", str(me), "--worker", "--tree", str(tree),
                   "--hist", str(hist), tk, "--to", end]
            cmd += ["--from", start] if start else []
            cmd += ["--cache", str(cache)] if cache is not None else []
            cmd += ["--max-days", str(max_days)] if max_days else []
            cmd += (["--load-only"] if load_only else
                    ["--out", str(out), "--manifest", str(manifest_file), "--side", side])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode:
                raise RuntimeError(f"{tree.name}/{tk}: {proc.stderr[-1500:]}")

        print(f"[replay-ab] loading history for {len(tickers)} tickers …", file=sys.stderr)
        for tk in tickers:                         # sequential: one fetch per ticker
            run(root, tk, None, load_only=True)
        if not (hist / f"{MARKET}.pkl").exists():  # the market proxy, once per fetch
            try:
                run(root, MARKET, None, load_only=True)
            except RuntimeError as exc:
                print(f"[replay-ab] {MARKET} unavailable ({exc})", file=sys.stderr)
        if not (hist / f"{MARKET}.pkl").exists():
            raise ValueError("missing market reference")
        _costs()
        if not math.isfinite(a.cash) or a.cash <= 0:
            raise ValueError("invalid account capital")
        if a.monthly_data_usd is not None and not 0 <= a.monthly_data_usd < math.inf:
            raise ValueError("invalid data subscription")
        trees = {"base": base_tree, "change": change_tree}
        manifest = {"version": 1, "market": MARKET, "universe": tickers,
                    "owner": a.owner and hashlib.sha256(a.owner.encode()).hexdigest()[:12],
                    "links": freeze_links(tickers, hist, a.owner)}
        if not start:
            # One independent reference calendar for both sides and all symbols.
            _costs()
            day_list = pickle.loads((hist / f"{MARKET}.pkl").read_bytes())["days"]
            start = pd.Timestamp(day_list[1]).date().isoformat()
            if max_days:
                for tk in tickers:
                    run(root, tk, None, load_only=True)
        from stockanalyzer.etf_links import EtfLink
        links = [EtfLink(**m["link"]) for m in manifest["links"].values() if m["link"]]
        for link in links:
            if not (hist / f"{link.underlying}.pkl").exists():
                run(root, link.underlying, None, load_only=True)
        manifest["strategies"] = {}
        for side, tree in trees.items():
            out = scratch / f"{side}-roster.json"
            subprocess.run([sys.executable, "-I", str(me), "--roster", "--tree", str(tree),
                            "--out", str(out)], check=True, capture_output=True)
            manifest["strategies"][side] = json.loads(out.read_text(encoding="utf-8"))
        manifest["code"] = {side: tree_fingerprint(tree) for side, tree in trees.items()}
        manifest["picked"] = max_days and {tk: [p["day"] for p in json.loads(
            (hist / f"{tk}.picks-{max_days}-{start}-{end}.json").read_text(encoding="utf-8"))]
            for tk in tickers}
        costs = _costs()
        manifest["account"] = {
            "cash": a.cash, "sizing": "whole shares within the bot's own stake",
            "settlement": "sale proceeds buy again from the next bank and exchange day",
            "exposure": "one position per symbol and per underlying, whichever bots ask",
            "priority": economics.PRIORITY,
            "costs": {k: getattr(costs, k) for k in ("ORDER_FEE", "PER_SHARE", "BPS", "MIN_NET_TO_FEE",
                                                     "STAKE_USD")}}
        freeze_inputs(manifest, hist, start, end)
        manifest_file = write_manifest(manifest, local / "manifests")
        if not all(usable_days(manifest, tk) for tk in tickers):
            raise ValueError("no usable sessions: " + " | ".join(input_problems(manifest)))
        jobs = [(side, tree, tk) for tk in tickers for side, tree in trees.items()]
        print(f"[replay-ab] {len(jobs)} jobs, {a.jobs} at a time …", file=sys.stderr)
        with ThreadPoolExecutor(max_workers=a.jobs) as pool:
            list(pool.map(lambda j: run(j[1], j[2], scratch / f"{j[0]}-{j[2]}.json", side=j[0]),
                          jobs))

        hits, replayed, parity_checked, parity_bad = 0, 0, 0, []
        portfolio: dict[str, str] = {}
        later: list[bool] = []
        unfilled: list[str] = []

        def collect(side: str, tree: Path) -> dict:
            nonlocal hits, replayed, parity_checked, parity_bad
            raw = []
            for tk in tickers:
                data = json.loads((scratch / f"{side}-{tk}.json").read_text(encoding="utf-8"))
                hits += data.get("cache_hits", 0)
                later.append(data["lists_later"])
                raw += data["rows"]
            # Cross-ticker step, run with the tree's own code (see portfolio_worker).
            rows_in, rows_out = scratch / f"{side}-rows.json", scratch / f"{side}-linked.json"
            rows_in.write_text(json.dumps(raw, default=str), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-I", str(me), "--tree", str(tree),
                                   "--portfolio", str(rows_in), str(manifest_file),
                                   "--out", str(rows_out)], capture_output=True, text=True)
            if proc.returncode:
                raise RuntimeError(f"{side} portfolio step: {proc.stderr[-1500:]}")
            linked = json.loads(rows_out.read_text(encoding="utf-8"))
            if linked["applied"]:
                ref = linked["refused"]
                portfolio[side] = (f"{', '.join(linked['links']) or 'none detected'}; "
                                   f"{len(ref)} trades refused"
                                   + (": " + "; ".join(f"{t['day']} {t['ticker']} `{t['trader']}` "
                                                       f"in {t['in']} R {t['r']}"
                                                       for t in ref[:30])
                                     + (f"; … {len(ref) - 30} more" if len(ref) > 30 else "")
                                     if ref else ""))
            # shock trades, marked on both the linked rows and every entry (paired test)
            mark_shocks({(r["ticker"], r["day"]): r for r in raw}, frames)
            mark_shocks({(r["ticker"], r["day"]): r for r in linked["rows"]}, frames)
            raw_rows[side] = {(r["ticker"], r["day"]): r for r in raw}
            rows = {}
            for r in linked["rows"]:
                if (r["ticker"], r["day"]) in rows:
                    raise ValueError("duplicate ticker-day")
                rows[(r["ticker"], r["day"])] = r
                unfilled.extend(f"{r['day']} {r['ticker']} {x}" for x in r.get("unfilled") or [])
                replayed += bool(r.get("replayed", True)) and side == "change"
                if side == "change" and "parity" in r:
                    parity_checked += 1
                    parity_bad += [f"{r['ticker']} {r['day']}: {x}" for x in r["parity"]]
            return rows

        frames = load_frames(hist, tickers)
        raw_rows: dict = {}
        linked_rows = {side: collect(side, tree) for side, tree in trees.items()}
        cmp_ = compare(linked_rows["base"], linked_rows["change"], raw_change=raw_rows.get("change"))
        worst = {side: economics.cautious(rows, frames) for side, rows in linked_rows.items()}
        account = {side: account_views(rows.values(), links, a.cash, a.monthly_data_usd,
                                       manifest["strategies"][side], all(later))
                   for side, rows in raw_rows.items()}
        independent = economics.evidence(raw_rows["base"], raw_rows["change"])
        days = sorted({d for _, d in cmp_["keys"]})
        if not days or {tk for tk, d in cmp_["keys"]} != set(tickers) or not replayed:
            raise ValueError("no comparable days for one or more requested tickers")
        complete = set.intersection(*(set(usable_days(manifest, tk)) for tk in tickers))
        ctx = {"base": a.base,
               "change": a.change or (_git("branch", "--show-current", cwd=root) or "working tree"),
               "mode": a.mode if not a.tickers else "custom", "tickers": tickers,
               "fetched": hist.name, "fund_links": manifest["links"], "owner_links": bool(a.owner),
               "manifest": manifest_file.stem, "input_problems": input_problems(manifest),
               "input_coverage": sum(len(usable_days(manifest, tk)) for tk in tickers)
               / (len(tickers) * len(manifest["sessions"])),
               "start": start or (days[0] if days else "?"), "end": days[-1] if days else end,
               "wall": round(time.time() - t0), "cache_hits": hits, "portfolio": portfolio,
               "parity": (f"{parity_checked} replayed ticker-days, "
                          + (f"{len(parity_bad)} mismatches: " + "; ".join(parity_bad[:10])
                             if parity_bad else "replay book and harness agree")
                          if parity_checked else None),
               "complete_dates": sorted(complete), "expected_dates": manifest["sessions"],
               "coverage": (f"{len(complete)} of {len(manifest['sessions'])} dates have all symbols, "
                            f"{len(days) - len(complete)} have some and {len(manifest['sessions']) - len(days)} "
                            f"have none. Bots replayed on {replayed} of {cmp_['days']} usable ticker-days "
                            f"({'all usable days' if not max_days else f'≤{max_days}/ticker: gap ≥1% days, then the widest ranges'}). "
                            f"Setups on all {cmp_['days']} usable ticker-days")}
        from stockanalyzer import setup_bots, replay as controlled, scored_bots
        roster = (set(setup_bots.bot_names()) | {b.name for b in scored_bots.BOTS}
                  | {cfg.name for mod in controlled.SETUPS.values() for cfg in mod.VARIANTS}
                  | {c.name for c in controlled.reversal.REVERSAL_VARIANTS}
                  | {name for name, _ in controlled.GAP_BOTS})
        unobserved = sorted(roster - set(cmp_["economics"]))
        report = render(cmp_, ctx)
        report += "\n\n" + "\n".join(economics.table(independent, "Independent strategies"))
        report += "\n\n## What the bars cannot show (change side)\n\n" + ("\n".join(
            f"- `{bot}`: {x['fills']} purchases below the bar's open that nobody saw the worker get, {x['stops']} "
            f"stops whose bar traded lower, {x['missing']} trades without their bars. At worst {x['usd']:+.2f} $."
            for bot, x in sorted(worst["change"][1].items())) or "Nothing: every fill was at an open or a target.")
        report += "\n\n## Sessions left out of both sides\n\n" + ("\n".join(
            f"- {line}" for line in ctx["input_problems"]) or "None: every expected bar is there.")
        if unfilled:
            report += ("\n\nSignals the base booked on a session's last bar, with no later price to "
                       "fill at or leave at. They are no trade: " + "; ".join(unfilled))
        report += "\n\n" + render_account(account, manifest_file.stem, replayed, cmp_["days"])
        if unobserved:
            report += "\n\nNo observed fills on either side (inconclusive): " + ", ".join(unobserved)

        sys.stdout.buffer.write(report.encode("utf-8"))
        if a.report:
            Path(a.report).write_text(report, encoding="utf-8")
        rows_id = None
        if a.rows:                                 # "linked": what the statistics below are made of
            raw = json.dumps(
                {"manifest": manifest, "hist": str(hist), "later": all(later),
                 "linked": {side: list(rows.values()) for side, rows in linked_rows.items()},
                 **{side: list(rows.values()) for side, rows in raw_rows.items()}}, default=str).encode()
            Path(a.rows).write_bytes(raw)
            rows_id = hashlib.sha256(raw).hexdigest()
        if a.json_out:
            Path(a.json_out).write_text(json.dumps(
                {"ctx": ctx, "rows": rows_id, "unobserved": unobserved, "verdict": exit_code(cmp_), "regressions": cmp_["regressions"],
                 "changed_bots": cmp_["changed_bots"], "book": cmp_["book"],
                 "bots": cmp_["bots"], "diff_days": len(cmp_["diff_days"]),
                 "errors": len(cmp_["errors"]), "noise": cmp_["noise"],
                 "exposures": cmp_["exposures"], "account": account, "independent": independent,
                 "economics": cmp_["economics"], "unfilled": unfilled, "all_days": not max_days,
                 "cautious": economics.evidence(worst["base"][0], worst["change"][0]),
                 "doubts": worst["change"][1],
                 "input_problems": ctx["input_problems"], "signal_only": len(cmp_["signal_only"]),
                 "added": cmp_["added"], "paired": cmp_["paired"],
                 "report": report}, default=str),
                encoding="utf-8")
        return exit_code(cmp_)
    except Exception as exc:                       # surface, don't hide
        print(f"[replay-ab] ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        for tree in (base_tree, change_tree if a.change else None):
            if tree is not None:
                subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=root,
                               capture_output=True)
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
