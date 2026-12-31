"""What a claimed improvement needs besides good numbers (``docs/algo-gate.md``).

- **Parity.** The replay was seen to trade like the worker: a file written by
  ``live_parity.py simulate --evidence``, bound to the code, the bars and every session of its
  window. The match is worked out again here from both sides' trades, never read from the file.
- **Drift.** Trades that match still differ in dollars. How much is measured from the same file and
  charged to the claimed gain (``with_drift``).
- **Account.** The router, the replay's shared account and an account worked out by hand agree on
  the claim's own orders: a file of ``account_check.py --evidence``.
- **Time order.** The rule was committed before the first session it is judged on, and neither the
  bots' code nor the code that measures them moved unseen since.
- **Coverage.** Each named test says which changed code it covers, and how, and was seen to run it.

Whatever can't be shown gives a reason to HOLD. None of it says that a setup is bad.
"""
from __future__ import annotations

import ast
import difflib
import hashlib
import json
import math
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

if __package__:
    from . import algo_economics as economics, algo_replay_ab as ab
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import algo_economics as economics
    import algo_replay_ab as ab

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))          # last: live_parity.py --tree puts another tree first

VERSION = 2
BAR_S = economics.BAR_S
RISK_TOL = 0.10                 # of the replay's planned risk: a different quote, not another trade
SIZE_TOL = 0.02                 # of the money put in
# How much has to be seen before a replay may stand for the live bot. A floor for coverage, not a
# confidence level: signals of one day or one sector move together, so 29 of them say less than
# 29 independent ones would. Too few means HOLD, never a verdict against the bot.
MIN_SIGNALS = 29
CENT = .01
CONFLICTS = "conflicts.json"    # bars two downloads disagree on (``parity_archive``)


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def sessions(start: str, end: str) -> list[str]:
    from stockanalyzer.data.schedule import calendar
    return [f"{d:%Y-%m-%d}" for d in calendar().sessions_in_range(start, end)]


# --------------------------------------------------------------------------- #
# Did the worker and the replay make the same trade?
# --------------------------------------------------------------------------- #
def signal_gap(live: dict, replayed: dict) -> str:
    """What separates two entries of one bot, or "" when both acted on the same signal: bought
    in the same five-minute bar, on one plan, with the same money. Prices are measured against
    the planned risk, because a quarter percent of the price can be half of it."""
    risk = replayed["entry"] - replayed["stop"]
    if not risk > 0:
        return "no planned risk to measure with"
    shift = int(live["ts"] // BAR_S) - int(replayed["ts"] // BAR_S)
    if shift:
        return f"{shift:+d} bars apart"
    for field in ("entry", "stop", "target"):
        gap = (live[field] - replayed[field]) / risk
        if not abs(gap) <= RISK_TOL + 1e-9:
            return f"{field} {gap:+.2f} R apart"
    mine, other = (side["shares"] * side["entry"] for side in (live, replayed))
    if not other > 0:                       # two empty trades would be "equal", and have no R
        return "no money in the replay's trade"
    return "" if abs(mine - other) <= SIZE_TOL * other else f"${mine:.0f} against ${other:.0f}"


def exit_gap(live: dict, replayed: dict) -> str:
    """How far apart two exits for the same reason were, or "" within the tolerance."""
    if live["exit"] is None or replayed["exit"] is None:
        return "exit unknown"
    gap = (live["exit"] - replayed["exit"]) / (replayed["entry"] - replayed["stop"])
    return "" if abs(gap) <= RISK_TOL + 1e-9 else f"exit {gap:+.2f} R apart"


def agree(live: dict | None, replayed: dict | None) -> bool:
    """The same trade by every rule above."""
    return bool(live and replayed and not signal_gap(live, replayed) and live["why"] == replayed["why"]
                and not exit_gap(live, replayed))


# --------------------------------------------------------------------------- #
# What trades that match still differ by.
# --------------------------------------------------------------------------- #
def permitted(gross_r: float = 1.0) -> float:
    """About the most, in R, that two trades may differ in dollars and still count as the same: the
    tolerance at the entry, again at the exit, and the one on the money."""
    return 2 * RISK_TOL + SIZE_TOL * max(1.0, abs(gross_r))


def exit_kind(why: str) -> str:
    """``stop_hit`` in the book and ``stop`` in the setups' harness are one exit."""
    return str(why).split("_")[0]


def drift(pairs: list[tuple[str, dict, dict]]) -> dict:
    """Worker minus replay on matched trades, ``pairs`` of (day, live, replayed). Dollars, and R of
    the replay's planned risk, below zero where the worker earned less. ``exits`` has the same per
    kind of exit, because a slipped stop disappears in the average of many exact targets."""
    kinds = defaultdict(list)
    for day, live, replayed in pairs:
        gap = live["net"] - replayed["net"]
        r = gap / (replayed["shares"] * (replayed["entry"] - replayed["stop"]))
        if not math.isfinite(r):
            raise ValueError(f"{day}: a matched trade without a net result")
        kinds[exit_kind(live["why"])].append((day, gap, r))

    def told(found):
        rs = [r for *_, r in found]
        return {"pairs": len(found), "days": len({day for day, *_ in found}), "net_usd": sum(usd for _, usd, _ in found),
                "mean_r": statistics.fmean(rs) if rs else None, "worst_r": max(rs, key=abs, default=0.0)}
    return {**told([x for found in kinds.values() for x in found]), "exits": {k: told(x) for k, x in kinds.items()}}


def charge(seen: list[dict | None], gross_r: float = 1.0) -> float:
    """What a claim is charged, in R, for one trade. ``seen``: what ``drift`` says about its own kind of
    exit, for the bot and for the bot it copies, None where that kind was never compared.

    The widest gap seen, in either direction. It is no confidence bound and no average: days move
    together, so their number doesn't say how sure a mean is. A kind seen on fewer than
    ``MIN_SIGNALS`` days is charged at least all that a match permits."""
    widest = [abs(x["worst_r"]) for x in seen if x]
    enough = all(x and x["days"] >= MIN_SIGNALS for x in seen)
    return max(widest if enough else [permitted(gross_r), *widest])


def _drifts(bot: str, parity: dict) -> list[dict]:
    """The drift of ``bot`` and, for a copy, of the bot it follows."""
    return [(parity["bots"].get(name) or {}).get("drift") or drift([])
            for name in filter(None, (bot, parity["copies"].get(bot)))]


def with_drift(base: dict, change: dict, parity: dict) -> tuple[dict, dict]:
    """The rows of both sides, ``{(ticker, day): row}``, as far against the claim as the worker was
    seen to stray from the replay. A trade both sides made strays alike in both: it is charged on
    both and leaves the difference alone. One that only the base made is credited, one that only the
    change made is charged, each by its own kind of exit (``charge``)."""
    def usd(t):
        seen = [d["exits"].get(exit_kind(t["why"])) for d in _drifts(t["trader"], parity)]
        return charge(seen, t["gross_r"]) * t["shares"] * (t["entry"] - t["stop"])

    def side(rows, others, sign):
        out = {}
        for key, row in rows.items():
            both, trades = {ab._tkey(t) for t in others.get(key, {}).get("trades") or []}, []
            for t in row.get("trades") or []:
                if "net_usd" in t:
                    by = usd(t) * (-1 if ab._tkey(t) in both else sign)
                    t = {**t, "net_usd": t["net_usd"] + by, "stress_usd": t["stress_usd"] + by}
                trades.append(t)
            out[key] = {**row, "trades": trades}
        return out
    return side(base, change, 1), side(change, base, -1)


def drift_note(bot: str, parity: dict) -> str:
    return "; ".join(
        f"{x['pairs']} matched trades on {x['days']} days, worker minus replay {x['net_usd']:+.2f} $"
        + ("" if x["mean_r"] is None else f", mean {x['mean_r']:+.3f} R, furthest {x['worst_r']:+.3f} R")
        + ". Charged a trade, by its exit: "
        + "".join(f"{kind} {charge([k]):.3f} R ({k['pairs']} on {k['days']} days, furthest {k['worst_r']:+.3f} R), "
                  for kind, k in sorted(x["exits"].items()))
        + f"at least {permitted():.2f} R for a kind seen on fewer than {MIN_SIGNALS} days" for x in _drifts(bot, parity))


# --------------------------------------------------------------------------- #
# The parity file.
# --------------------------------------------------------------------------- #
def code_id(tree: Path, tools=("live_parity.py", "algo_evidence.py")) -> dict:
    """The bots' code, the programs that compare it and the packages both run on. Any edit makes
    older evidence void."""
    seen = hashlib.sha256()
    for name in tools:
        seen.update(Path(__file__).with_name(name).read_bytes())
    return {"app": ab.tree_fingerprint(Path(tree)), "tools": seen.hexdigest(), "packages": ab.packages()}


def data_id(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(folder).iterdir())
            if p.suffix in (".pkl", ".minutes") or p.name in ("fund-names.json", CONFLICTS)}


def seal(path: Path, body: dict) -> dict:
    """Write ``body`` with a hash of itself, so that a later edit shows."""
    body = json.loads(json.dumps(body, default=str))
    out = {**body, "id": digest(body)}
    Path(path).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def _edited(data: dict) -> bool:
    return data["id"] != digest({k: v for k, v in data.items() if k != "id"})


def write_parity(path: Path, **body) -> dict:
    """``body``: code, data, hist, window [first, last], tickers {ticker: underlying}, settings,
    sessions [[ticker, day, minutes expected, [minutes missing]]] and lines (``live_parity.pair``
    with a day). ``drift`` per bot is added for the reader; ``read_parity`` works it out again."""
    pairs = defaultdict(list)
    for x in body["lines"]:
        if agree(x.get("live"), x.get("replay")):
            pairs[x["trader"]].append((x["day"], x["live"], x["replay"]))
    return seal(path, {"version": VERSION, **body, "drift": {bot: drift(found) for bot, found in pairs.items()}})


def read_parity(path, tree: Path = ROOT) -> dict:
    """``{"problems", "window", "bots", "tickers", "copies"}``. A problem voids the whole file.
    ``window`` is the file's own [first, last]; whether it is the claim's says ``other_window``."""
    try:
        return _read_parity(json.loads(Path(path).read_text(encoding="utf-8")), Path(tree))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"problems": [f"unreadable ({type(exc).__name__}: {exc})"], "window": None, "bots": {}, "tickers": [],
                "copies": {}}


def _read_parity(data: dict, tree: Path) -> dict:
    from stockanalyzer import scored_bots
    problems = []
    if data.get("version") != VERSION:
        raise ValueError(f"version {data.get('version')}, this reads {VERSION}")
    if _edited(data):
        problems.append("edited after it was written")
    if data["code"] != code_id(tree):
        problems.append("made with other code, run it again")
    folder = Path(data["hist"]) if Path(data["hist"]).is_absolute() else ROOT / data["hist"]
    lost = [n for n, sha in data["data"].items() if not (folder / n).is_file()
            or hashlib.sha256((folder / n).read_bytes()).hexdigest() != sha]
    if lost or not data["data"]:
        problems.append(f"its bars are gone or changed: {', '.join(lost[:5]) or 'none recorded'}")
    elif CONFLICTS in data["data"]:         # both sides read the same bar, but nobody knows if it is the true one
        first, last = data["window"]
        found = json.loads((folder / CONFLICTS).read_text(encoding="utf-8"))
        # No lower limit: the first session already reads a year of daily and five years of weekly bars.
        # Bars after the last session are out of reach, since every chart is cut at the moment of the
        # decision (``live_parity.Feed.frame``, ``asof.asof_reports``).
        disputed = sorted({(day, c["symbol"], c["frame"]) for c in found
                           if (day := date.fromisoformat(c["t"][:10]).isoformat()) <= last})
        if disputed:
            problems.append(f"two downloads disagree on bars its decisions may have read: {len(disputed)} days of a chart, "
                            f"{sum(x[0] < first for x in disputed)} of them before its window, first {' '.join(disputed[0])}")
    if data["settings"].get("path") != "minutes" or data["settings"].get("cache") != "live":
        problems.append("not run on real minute bars with the app's own cache")
    tickers = data["tickers"]
    due = {(t, d) for t in tickers for d in sessions(*data["window"])}
    ran = [(t, d) for t, d, _, _ in data["sessions"]]
    if len(ran) != len(set(ran)):
        problems.append("a session is in it twice")
    if gone := sorted(due - set(ran)):
        problems.append(f"{len(gone)} of {len(due)} sessions missing, first {' '.join(gone[0])}")
    if not due or set(ran) - due:
        problems.append("sessions outside its window")
    # What a missing minute does depends on its five-minute bar (``live_parity.Feed._i5``). With all five
    # absent, or no minute file, the worker walks the bar's assumed path (open, low, high, close), so it
    # can't show a surprise inside the bar. With only some absent it is shown the bar built from the
    # minutes that are there: in the gap the price stands still, before the first one there is no bar yet,
    # and an extreme of the gap shows only once the bar is complete. A difference may then come from the
    # gap, and so may an agreement. Nor is a missing minute proof that nobody traded: it may never have
    # been delivered. The whole session is asked for, not just the minutes from a trade's entry to its
    # exit: the file holds booked trades only, so nothing in it shows that a gap elsewhere hid no fill.
    # Leaving the session out is no way round it, since thin sessions are where stops slip the most.
    if gaps := [(t, d, n, gone) for t, d, n, gone in data["sessions"] if gone or not n]:
        shown = "; ".join(f"{t} {d} lacks {len(gone)} of {n} ({', '.join(gone[:3])}{' ...' if len(gone) > 3 else ''})"
                          for t, d, n, gone in gaps[:3])
        problems.append(f"{len(gaps)} of {len(ran)} sessions miss minute bars, so a fill or a stop gap there "
                        f"would be a guess: {shown}")
    keys = Counter((x["trader"], x["ticker"], x["day"]) for x in data["lines"])
    if twice := [k for k, n in keys.items() if n > 1]:
        problems.append(f"the same trade twice: {' '.join(twice[0])}")
    if {(t, d) for _, t, d in keys} - set(ran):
        problems.append("trades on a session that was not compared")
    bots: dict[str, dict] = {}
    for x in data["lines"]:
        seen = bots.setdefault(x["trader"], {"signals": set(), "matched": 0, "apart": [], "unsure": [], "drift": []})
        live, replayed, where = x.get("live"), x.get("replay"), f"{x['day']} {x['ticker']}"
        if not live or not replayed:
            seen["apart"].append(f"{where} only {'live' if live else 'in the replay'}")
        elif gap := signal_gap(live, replayed):
            seen["apart"].append(f"{where} {gap}")
        elif live["why"] != replayed["why"]:
            seen["apart"].append(f"{where} left for {live['why']} and {replayed['why']}")
        elif gap := exit_gap(live, replayed):
            seen["unsure"].append(f"{where} {gap}")
        else:
            seen["matched"] += 1
            seen["drift"].append((x["day"], live, replayed))
            # Two funds on one stock, or two bots on one signal, are one observation.
            seen["signals"].add((tickers[x["ticker"]], x["day"]))
    return {"problems": problems, "window": data["window"], "tickers": sorted(tickers),
            "copies": {b.name: b.base for b in scored_bots.BOTS},
            "bots": {k: {**v, "signals": len(v["signals"]), "days": len({d for _, d in v["signals"]}),
                         "drift": drift(v["drift"])} for k, v in bots.items()}}


def other_window(parity: dict | None, evidence: dict) -> str:
    """Why the parity file is not about the claim's own sessions, or "". Exactly the same first and last
    day are asked for: a file started a day later leaves out the trade that differed on that day, and
    nothing else in it would show that."""
    claimed = [evidence.get("first_session"), evidence.get("last_session")]
    if parity is None or parity["problems"] or None in claimed:
        return ""                               # held already: ``unproven``, or ``chronology`` for the dates
    if parity.get("window") == claimed:
        return ""
    return (f"The parity evidence is for {' to '.join(map(str, parity.get('window') or ['no window']))}, the claim for "
            f"{' to '.join(claimed)}. Run it on exactly the claim's sessions, or a trade that differed can be left out.")


def unproven(bot: str, parity: dict | None, universe: str | None = None) -> str:
    """Why a replay of ``bot`` cannot show an improvement of the live bot, or "". Always open,
    never a verdict against the bot."""
    if bot.startswith(economics.FORMING_BAR_BOTS):
        return ("inconclusive. The live bot reads an unfinished bar. "
                "Verify worker parity before using this replay for promotion")
    if parity is None:
        return "inconclusive. No parity evidence (live_parity.py simulate --evidence, then --parity)"
    if parity["problems"]:
        return "inconclusive. The parity evidence does not count: " + "; ".join(parity["problems"])
    if absent := set(economics.MODES.get(universe, ())) - set(parity["tickers"]):
        return f"inconclusive. The parity evidence leaves out {', '.join(sorted(absent))}"
    # A copy buys on its base's signal: it adds none, so the base must have been proven too.
    for name in filter(None, (parity["copies"].get(bot), bot)):
        seen = parity["bots"].get(name) or {"signals": 0, "days": 0, "matched": 0, "apart": [], "unsure": []}
        if seen["apart"]:
            return (f"inconclusive. Worker and replay part on {len(seen['apart'])} trades of {name} "
                    f"({seen['matched']} agree), first {seen['apart'][0]}")
        if seen["unsure"]:
            return (f"uncertain. {len(seen['unsure'])} exits of {name} were not the replay's price, "
                    f"first {seen['unsure'][0]}")
        if seen["signals"] < MIN_SIGNALS:
            return (f"inconclusive. Worker and replay agree on {seen['signals']} distinct signals of {name}, on "
                    f"{seen['days']} dates. {MIN_SIGNALS} are asked for, as coverage and not as a confidence level")
    return ""


# --------------------------------------------------------------------------- #
# Do the router and the shared account keep the claim's own orders like an account that shares
# none of their code?
# --------------------------------------------------------------------------- #
ACCOUNT_VERSION = 1
ACCOUNT_TOOLS = ("account_check.py", "algo_economics.py", "algo_replay_ab.py", "algo_evidence.py")


def read_account(path, history: dict, tree: Path = ROOT) -> dict:
    """``{"problems", "notes", "bots"}`` of a file from ``account_check.py --evidence``, which has
    to come from the very rows ``history`` was worked out from."""
    try:
        return _read_account(json.loads(Path(path).read_text(encoding="utf-8")), history, Path(tree))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"problems": [f"Account check unreadable ({type(exc).__name__}: {exc})."], "notes": [], "bots": []}


def _read_account(data: dict, history: dict, tree: Path) -> dict:
    problems, notes, sides = [], [], data["sides"]
    if data["version"] != ACCOUNT_VERSION:
        raise ValueError(f"version {data['version']}, this reads {ACCOUNT_VERSION}")
    if _edited(data):
        problems.append("edited after it was written")
    if data["code"] != code_id(tree, ACCOUNT_TOOLS):
        problems.append("made with other code")
    if data["rows"] != history.get("rows") or f"manifest-{data['manifest']}" != history["ctx"].get("manifest"):
        problems.append("made from another replay")
    for name in ("base", "change"):
        x = sides[name]
        # An empty value of another kind must not read as "no differences".
        if not isinstance(x["hold"], str) or not x["hold"] and not (
                isinstance(x["differ"], dict) and isinstance(x["mispriced"], list) and isinstance(x["by_bot"], dict)):
            raise TypeError(f"{name} is not what account_check.py writes")
        if x["hold"]:
            problems.append(f"{name}: {x['hold']}")
            continue
        if x["differ"]:
            first, lines = next(iter(x["differ"].items()))
            problems.append(f"{name}: {len(x['differ'])} of {x['orders']} orders differ, first {first}: {'; '.join(lines)}")
        if x["mispriced"]:
            problems.append(f"{name}: {len(x['mispriced'])} trades are not worth what an independent calculation gives, "
                            f"first {x['mispriced'][0]}")
        if not abs(x["gap"]["unexplained"]) < CENT:
            problems.append(f"{name}: {x['gap']['unexplained']:+.2f} $ between router and shared account that whole-cent "
                            "prices don't explain")
        notes.append(f"Account check, {name}: {x['orders']} orders, {x['taken']} taken alike by router, shared account and an "
                     f"account worked out by hand. Router {x['router_usd']:+.2f} $, shared account {x['shared_usd']:+.2f} $; "
                     f"whole-cent prices explain {x['gap']['rounding']:+.2f} $ of the gap. Fills are the replay's.")
    if not problems and not sides["change"]["router_usd"] >= sides["base"]["router_usd"] - CENT / 2:
        problems.append(f"at the broker's whole-cent prices the account falls from {sides['base']['router_usd']:+.2f} to "
                        f"{sides['change']['router_usd']:+.2f} $")
    return {"problems": [f"Account check: {x}." for x in problems], "notes": [] if problems else notes,
            "bots": sorted(sides["change"].get("by_bot") or {})}


# --------------------------------------------------------------------------- #
# Was the rule there before the sessions it is judged on?
# --------------------------------------------------------------------------- #
FROZEN = ("claim", "family", "universe", "effect_usd", "min_changed", "first_session", "last_session")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def _frozen(data: dict) -> dict:
    return {k: data.get(k) for k in FROZEN}


# What the bots run is everything the worker imports, except the two threads it starts beside the
# radar: they read the book and decide nothing, and the report one would drag the replay in.
WORKER = "stockanalyzer/radar_worker.py"
ASIDE = frozenset(("stockanalyzer/dailyreport.py", "stockanalyzer/brokers/poller.py"))
# What measures them is everything these import on top of that.
JUDGES = tuple(f"scripts/{name}.py" for name in ("algo_gate", "algo_probe", "algo_replay_ab", "live_parity",
                                                 "account_check", "algo_trace"))
# app.py runs bots between its screens, and a package can change a number anywhere.
OPEN = ("app.py", "requirements.txt", "requirements.lock", ".python-version")


def _reach(root: Path, starts, aside=frozenset()) -> set[str]:
    """Every path ``starts`` import, at any depth and wherever in the file, with those that are not
    there: a deleted module that is still imported counts too."""
    seen, todo = set(), list(starts)
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            tree = ast.parse((root / path).read_bytes())
        except (OSError, SyntaxError, ValueError):
            continue
        here = path.split("/")[:-1]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".") for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = here[:len(here) - node.level + 1] if node.level else []
                names = [[*base, *(node.module.split(".") if node.module else []), a.name] for a in node.names]
            else:
                continue
            for name in names:
                found = {f"{'/'.join(parts[:k])}{end}" for parts in (name, [*here, *name])   # a script sees its folder
                         for k in range(1, len(parts) + 1) for end in (".py", "/__init__.py")}
                if not aside & found:
                    todo += found
    return seen


def _same_program(root: Path, freeze: str, path: str) -> bool:
    """Only comments or spacing differ."""
    def meaning(text):
        return ast.dump(ast.parse(text)) if path.endswith(".py") else [
            x for x in map(str.strip, text.splitlines()) if x and not x.startswith("#")]
    try:
        return meaning(_git(root, "show", f"{freeze}:{path}")) == meaning((root / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, subprocess.CalledProcessError):
        return False


def provenance(root: Path, freeze: str) -> dict[str, list[str]]:
    """What changed since ``freeze``, uncommitted edits too. ``rule``: the worker runs it. ``tool``:
    only the replay and the gate do. ``unclear``: could be either. Anything else, a screen for
    example, is left out."""
    moved = {*_git(root, "diff", "--name-only", "--no-renames", freeze).splitlines(),
             *_git(root, "ls-files", "--others", "--exclude-standard").splitlines()}
    rule, tool = _reach(root, [WORKER], ASIDE), _reach(root, JUDGES)
    known = (root / WORKER).is_file()
    out = {"rule": [], "tool": [], "unclear": []}
    for path in sorted(moved):
        inside = path.startswith("stockanalyzer/")
        if path in OPEN or inside and (not known or not path.endswith((".py", ".md"))):
            kind = "unclear"
        elif path in rule:
            kind = "rule"
        elif path in tool:
            kind = "tool"
        else:
            continue
        if not _same_program(root, freeze, path):
            out[kind].append(path)
    return out


def _few(paths: list[str]) -> str:
    return ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def chronology(path, evidence: dict, root: Path) -> tuple[list[str], list[str]]:
    """(problems, notes) of an improvement claim's time order. ``registered`` is only text; what
    counts is the oldest commit since which the ``FROZEN`` fields did not change. The reasons
    and tests may be completed later."""
    import pandas as pd
    from stockanalyzer.data.schedule import calendar
    first, last = evidence.get("first_session"), evidence.get("last_session")
    if not first or not last:
        return ["The claim names no first_session and last_session, so nothing shows that its rule "
                "came before its data."], []
    root = Path(root).resolve()
    try:
        name = Path(path).resolve().relative_to(root).as_posix()
        commits = _git(root, "log", "--format=%H", "--", name).split()
    except (ValueError, subprocess.CalledProcessError):
        commits = []
    if not commits:
        return ["The evidence file is not committed in this repository, so its age is unknown."], []
    freeze = None
    for sha in commits:
        try:
            if _frozen(json.loads(_git(root, "show", f"{sha}:{name}"))) != _frozen(evidence):
                break
        except (ValueError, AttributeError, subprocess.CalledProcessError):
            break
        freeze = sha
    if freeze is None:
        return ["The claim differs from the committed one. Commit it before its first session."], []
    problems = []
    # A commit can't be older than the ones it is built on, whatever its own date says.
    when = max(int(x) for x in _git(root, "log", "--format=%ct", freeze).split())
    stamp = f"{pd.Timestamp(when, unit='s', tz='UTC').tz_convert('America/New_York'):%Y-%m-%d %H:%M} New York"
    judged = sessions(first, last)
    if not judged:
        problems.append(f"No session between {first} and {last}.")
    elif when >= calendar().session_open(judged[0]).timestamp():
        problems.append(f"The rule was committed on {stamp}, after its first judged session {judged[0]} opened.")
    if not _git(root, "branch", "-r", "--contains", freeze):
        problems.append(f"Commit {freeze[:8]} is on no remote branch, so only this computer's clock vouches for it.")
    notes = [f"Rule frozen in {freeze[:8]}, dated {stamp}. Git dates are the author's own: compare "
             "the push time on GitHub before you approve."]
    moved = provenance(root, freeze)
    if moved["rule"]:
        problems.append(f"The bots' code changed after the rule was frozen in {freeze[:8]}: {_few(moved['rule'])}. "
                        "That is another rule. Freeze it again, with a first_session still to come.")
    if moved["unclear"]:
        problems.append(f"Changed after the freeze in {freeze[:8]}, and it can't be told whether a decision moved: "
                        f"{_few(moved['unclear'])}. Time order is not shown.")
    # The gate replays with today's code and the parity file names the code it was made with, so a
    # repaired tool can't pass on old numbers. That it was repaired must still be said.
    said = evidence.get("remeasured") or {}
    if silent := [p for p in moved["tool"] if not str(said.get(p) or "").strip()]:
        problems.append(f"The measuring code changed after the freeze in {freeze[:8]}: {_few(silent)}. The rule and its "
                        "sessions stay, measured anew: rerun replay and parity, and name each file with its reason "
                        "in `remeasured`.")
    notes += [f"Measured with a tool repaired after the freeze, {p}: {said[p]}" for p in moved["tool"] if p not in silent]
    return problems, notes


def window(evidence: dict, history: dict) -> tuple[list[str], list[str]]:
    """(problems, notes) about WHICH sessions a replay judged. New sessions may be added one by
    one, but there is one verdict, on the last. A session from before the claim never counts."""
    first, last = evidence.get("first_session"), evidence.get("last_session")
    ran = sorted(history.get("ctx", {}).get("expected_dates") or [])
    if not first or not last:
        return [], []                           # ``chronology`` already asks for them
    if not ran:
        return ["The replay doesn't say which sessions it judged."], []
    problems, due = [], sessions(first, last)
    if early := [d for d in ran if d < first]:
        problems.append(f"{len(early)} sessions before {first} were known when the rule was chosen. "
                        "They can't confirm it.")
    if late := [d for d in ran if d > last]:
        problems.append(f"{len(late)} sessions after the declared last one, {last}.")
    if gone := [d for d in due if d <= ran[-1] and d not in ran]:
        problems.append(f"{len(gone)} judged sessions are missing, first {gone[0]}.")
    if not early and due and ran[-1] < due[-1]:
        problems.append(f"Collecting: {len(set(due) & set(ran))} of {len(due)} sessions. One verdict, after {due[-1]}.")
    whole = history["ctx"].get("complete_dates") or []
    for bot in evidence.get("family", []):
        days = history["economics"].get(bot, {}).get("days")
        if days is not None and days < len(whole):
            problems.append(f"{bot}: judged on {days} dates, the replay had {len(whole)}. Dates were dropped.")
    unusable = len(set(ran) - set(whole))
    return problems, ([f"Uncertain: {unusable} of {len(ran)} sessions lack usable bars for at least one ticker."]
                      if unusable else [])


# --------------------------------------------------------------------------- #
# Does a named test cover what changed?
# --------------------------------------------------------------------------- #
KINDS = ("regression", "invariant")


def changed_names(static: list[dict]) -> set[str]:
    """``path::name`` of everything the static scan saw change; the path alone where it has no
    top-level names."""
    return {f"{item['path']}::{name.rsplit(' (', 1)[0]}" for item in static for name in item["functions"]} | {
        item["path"] for item in static if not item["functions"]}


def cited(proof) -> str:
    """The test an entry names. A bare string is an entry without its explanation."""
    return str(proof.get("test", "")) if isinstance(proof, dict) else str(proof)


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _names(node) -> set[str]:
    if isinstance(node, (*_DEFS, ast.ClassDef)):
        return {node.name}
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    return {t.id for t in targets if isinstance(t, ast.Name)}


def _parsed(root: Path, path: str) -> ast.Module | None:
    try:
        return ast.parse((Path(root) / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None


def _first(node) -> int:
    """The line a definition starts on, decorators included, as in ``co_firstlineno``."""
    return min([node.lineno, *(d.lineno for d in node.decorator_list)])


def _bodies(source: str) -> dict[str, tuple[str, int, int]]:
    """{qualified name: (what it does, first line, last line)} of every function."""
    out = {}

    def walk(node, prefix):
        for x in ast.iter_child_nodes(node):
            name = f"{prefix}.{x.name}" if isinstance(x, (*_DEFS, ast.ClassDef)) else prefix
            if isinstance(x, _DEFS):
                out[name] = ast.dump(x), _first(x), x.end_lineno
            walk(x, name)
    try:
        walk(ast.parse(source), "")
    except (SyntaxError, ValueError):
        pass
    return out


def _spans(node):
    """(kind, first line, last line) of every statement below ``node``. A compound one gives only
    its header, because a test that runs one branch of an ``if`` doesn't run the other. The header of
    a function runs when the function starts (``starts``), anything else when its line does
    (``lines``)."""
    for x in ast.walk(node):
        if isinstance(x, _DEFS):
            yield "starts", _first(x), max(_first(x), x.body[0].lineno - 1)
        elif isinstance(x, ast.Match):
            yield "lines", x.lineno, x.subject.end_lineno
        elif isinstance(x, (ast.stmt, ast.ExceptHandler)) and not isinstance(x, ast.ClassDef) and not (
                isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)):        # a docstring never runs
            body = getattr(x, "body", None)
            yield "lines", x.lineno, max(x.lineno, body[0].lineno - 1) if body else x.end_lineno


def new_lines(old: str | None, new: str) -> set[float]:
    """The lines of ``new`` that ``old`` doesn't have. Where lines were only taken away there is none
    to name: 7.5 says that something went between lines 7 and 8. A function that does what it did
    has no new line, whatever happened to its comments."""
    out, was = set(), _bodies(old or "")
    pairs = difflib.SequenceMatcher(None, (old or "").split("\n"), new.split("\n"), autojunk=False)
    for tag, _, _, a, b in pairs.get_opcodes():
        out |= {a + .5} if tag == "delete" else set() if tag == "equal" else set(range(a + 1, b + 1))
    same = [(first, last) for name, (does, first, last) in _bodies(new).items() if was.get(name, ("",))[0] == does]
    return {n for n in out if not any(first <= n <= last for first, last in same)}


def changed_lines(root: Path, merge_base: str, static: list[dict]) -> dict[str, set[float]]:
    """``new_lines`` of every Python file the static scan listed and that is still there."""
    out = {}
    for item in static:
        file = Path(root) / item["path"]
        if item["path"].endswith(".py") and file.exists():
            try:
                old = _git(root, "show", f"{merge_base}:{item.get('moved_from') or item['path']}")
            except subprocess.CalledProcessError:
                old = None
            out[item["path"]] = new_lines(old, file.read_text(encoding="utf-8"))
    return out


def not_run(root: Path, touched: dict[str, set[float]], trace: dict, test: str, cover: str, repaired: bool) -> str:
    """Why ``test`` wasn't seen to run the change in ``cover`` (``path::name``), or "". ``trace`` is
    what ``algo_trace.py`` wrote. Calls through other functions count. A function or method counts by
    its changed lines, and by being run at all where lines were only taken away.

    A changed constant has no line that runs in a test. What shows is a line that reads it: one in
    its own file, or, for a test that failed on the base (``repaired``), one anywhere that reads
    something of that name. A value read elsewhere is not enough for an invariant, since many modules
    have a ``VARIANTS``."""
    path, _, name = cover.partition("::")
    tree = _parsed(root, path) if name else None
    nodes = [n for n in tree.body if name in _names(n)] if tree else []
    if not nodes:
        return f"can't be seen to run {cover}, which has no code of its own left. Name the code that changed with it"
    ran = [x for key, x in trace.items() if key == test or key.startswith((test + "::", test + "["))]
    if not ran:
        return "left no trace of what it runs, so nothing shows that it runs the change"
    seen = {kind: defaultdict(set) for kind in ("lines", "starts")}
    for x in ran:
        for kind, files in x.items():
            for file, lines in files.items():
                seen[kind][file].update(lines)

    def hit(file, kind, first, last):
        return any(first <= n <= last for n in seen[kind][file])
    node = nodes[-1]
    if isinstance(node, (*_DEFS, ast.ClassDef)):
        spans, owned, mine = list(_spans(node)), defaultdict(list), []
        functions = [(_first(x), x.end_lineno) for x in ast.walk(node) if isinstance(x, _DEFS)]
        for n in touched.get(path, ()):
            if _first(node) <= n <= node.end_lineno:            # which function's line it is, innermost first
                owned[max((f for f in functions if f[0] <= n <= f[1]), default=None)].append(n)
        for owner, lines in owned.items():
            found = [s for s in spans if any(s[1] <= n <= s[2] for n in lines)]
            # No statement of its own: something was only taken away there, so running it is what shows.
            mine += found or ([("starts", owner[0], owner[0])] if owner else [])
        if not owned and isinstance(node, _DEFS):               # it lost its very last line
            mine = [("starts", _first(node), _first(node))]
        return "" if any(hit(path, *s) for s in mine) else f"never runs a changed line of {cover}"

    def reads(code, file, anywhere):
        at = {n.lineno for n in ast.walk(code) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
              or anywhere and isinstance(n, ast.Attribute) and n.attr == name}
        return any(hit(file, *s) for d in code.body if isinstance(d, (*_DEFS, ast.ClassDef))
                   for s in _spans(d) if any(s[1] <= n <= s[2] for n in at))
    if reads(tree, path, False) or repaired and any(
            reads(code, file, True) for file in list(seen["lines"]) if (code := _parsed(root, file))):
        return ""
    return (f"never reads {cover} in its own file. For a value read elsewhere cite a regression, which has to "
            "fail on the base")


def uncovered(proof, changed: set[str], on_base: dict[str, str], ran=None) -> str:
    """Why ``proof`` doesn't show yet that it covers the change, or "". A ``regression`` must
    fail an assertion on the base. An ``invariant`` holds on both sides and says why that is
    the proof. Either must be seen to run everything it covers: ``ran(test, cover, repaired)`` is
    ``not_run`` of this comparison. That either passes on the change is checked before
    (``algo_gate.judge``)."""
    if not isinstance(proof, dict) or proof.get("kind") not in KINDS or not str(proof.get("why") or "").strip():
        return "does not say what it proves (kind regression or invariant, covers, why)"
    covers = proof.get("covers")
    if not isinstance(covers, list) or not covers or set(covers) - changed:
        wrong = ", ".join(sorted(set(covers) - changed)) if isinstance(covers, list) and covers else "nothing"
        return f"covers no changed code ({wrong})"
    if proof["kind"] == "regression":
        got = on_base.get(proof["test"])
        if got is None:
            return "was not run on the base"
        if got == "passes":
            return "passes on the base too, so it shows no repair. If it is an invariant, say so and why"
        if got != "fails":
            return ("cannot run on the base (an import, an error, a skip or no case), so it caught no fault there. "
                    "Assert the fault through names the base has, or cite an invariant and say why")
    if ran is None:
        return "was not traced, so nothing shows that it runs the change"
    return "; ".join(filter(None, (ran(proof["test"], cover, proof["kind"] == "regression") for cover in covers)))


def base_outcome(report: Path) -> str:
    """"fails" (an assertion), "passes" or "cannot run" (an error, a skip, no case at all)."""
    from xml.etree import ElementTree
    try:
        cases = list(ElementTree.parse(report).iter("testcase"))
    except (OSError, ElementTree.ParseError):           # never started, or died while writing
        return "cannot run"
    failures = [f.get("message", "").lower() for c in cases for f in c.iter("failure")]
    # "Failed: " alone may be a timeout. "DID NOT RAISE" and "DID NOT WARN" are assertions.
    if any(m.startswith(("assert", "failed: did not ")) for m in failures):
        return "fails"
    broken = failures or any(c.find(k) is not None for c in cases for k in ("error", "skipped"))
    return "cannot run" if broken or not cases else "passes"
