"""Score every bot with RUBRIC.md and set the scores beside the measured results.

    python scripts/algo_replay_ab.py --base origin/devel --mode full --all-days --report .local/ab.md
    python algolab/scorecard/score.py .local/replay-ab/cache [--out algolab/scorecard/SCORES.md]

Reads the replay's cached per-ticker trades (one code hash only). The Murphy values are
judged by hand in ``bots.json``; frequency, risk and overlap are measured here.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[1] / "scripts")]
from algo_replay_ab import trade_basis  # noqa: E402  the A/B's own cost basis

COST = 0.0010          # round trip, share of price (10 bps, as in the A/B's cost table)
NEAR_MIN = 10          # an entry this close on the same ticker-day is the same trade
TINY_STOP = 0.0005     # a closer stop makes costs alone several R: listed, not averaged
CLEAR = 10             # every bot here is already code


def clamp(x):
    return max(0.0, min(1.0, x))


def often(per100):
    return clamp(math.log(per100 / 0.5) / math.log(10 / 0.5)) if per100 > 0 else 0.0


def low_risk(risk):
    return min(clamp((0.05 - risk) / 0.04), clamp((0.25 - COST / risk) / 0.20))


def stop_share(t):
    """Original stop distance as a share of price. Gap and reversal rows carry no stop;
    theirs is implied by exit and R (as in the A/B), so R = 0 gives None."""
    entry, stop = t["entry"], t.get("stop")
    if stop is None and t.get("r") and t.get("exit") is not None:
        stop = entry - (t["exit"] - entry) / t["r"]
    return (entry - stop) / entry if stop is not None and entry > stop else None


def minutes(t):
    return int(t[:2]) * 60 + int(t[3:5])


def spearman(xs, ys):
    def rank(v):
        s = sorted(v)
        return [s.index(x) + (s.count(x) - 1) / 2 for x in v]
    a, b = rank(xs), rank(ys)
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return num / den if den else float("nan")


def load(cache: Path):
    files = sorted(cache.glob("*.json"))
    hashes = {f.name.split("-")[0] for f in files}
    if len(hashes) != 1:
        raise SystemExit(f"expected one code hash in {cache}, found {sorted(hashes)}")
    trades, days, replayed, errors = defaultdict(list), set(), set(), 0
    for f in files:
        for day, row in json.loads(f.read_text(encoding="utf-8")).items():
            if row.get("error"):
                errors += 1
                continue
            key = (row["ticker"], day)
            days.add(key)
            if row.get("replayed"):
                replayed.add(key)
            for t in row["trades"]:
                trades[t["trader"]].append({**t, "key": key})
    return trades, days, replayed, errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cache", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    bots = {k: v for k, v in json.loads((HERE / "bots.json").read_text("utf-8")).items()
            if not k.startswith("_")}
    trades, days, replayed, errors = load(a.cache)
    rows, tiny = [], []
    for name, b in bots.items():
        murphy, ts = sum(b["M"]), trades.get(name, [])
        r = {"name": name, "kind": b["kind"], "murphy": murphy, "n": len(ts)}
        if b["kind"] != "swing" and ts:
            family = ts[0]["family"]
            seen = days if family == "setups" else replayed
            risk = median(x for x in map(stop_share, ts) if x)
            per100 = 100 * len(ts) / len(seen)
            F, L = often(per100), low_risk(risk)
            alone = sum(not any(o["key"] == t["key"]
                                and abs(minutes(o["in"]) - minutes(t["in"])) <= NEAR_MIN
                                for other, os in trades.items() if other != name for o in os)
                        for t in ts)
            net = []
            for t in ts:
                x, share = trade_basis(t)[0], stop_share(t)
                if x is not None and share and share < TINY_STOP:
                    tiny.append(f"`{name}` {t['key'][0]} {t['key'][1]} {t['in']}: stop "
                                f"{100 * share:.4f}% away, {x:+.1f} R after costs")
                elif x is not None:
                    net.append(x)
            fr, diff = 35 * math.sqrt(F * L), 10 * alone / len(ts)
            r.update(per100=per100, risk=risk, F=F, L=L, fr=fr, diff=diff,
                     total=murphy + fr + CLEAR + diff, dates=len({t["key"][1] for t in ts}),
                     avg=sum(net) / len(net), net=sum(net), costed=len(net),
                     win=100 * sum(x > 0 for x in net) / len(net))
        rows.append(r)
    done = sorted((r for r in rows if "total" in r), key=lambda r: -r["total"])
    out = [f"{len(days)} ticker-days, {len(replayed)} replayed for the gap and reversal bots, "
           f"{errors} errors; {min(d for _, d in days)} to {max(d for _, d in days)}", "",
           "| Bot | Score | Murphy /45 | Often + low risk /35 | Clear /10 | Different /10 | "
           "Trades (dates) | Per 100 ticker-days | Stop % | Win % | Avg net R | Net R |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in done:
        out.append(f"| `{r['name']}`{' (low n)' if r['n'] < 10 else ''} | **{r['total']:.0f}** | "
                   f"{r['murphy']} | {r['fr']:.0f} (F {r['F']:.2f}, L {r['L']:.2f}) | {CLEAR} | "
                   f"{r['diff']:.0f} | {r['n']} ({r['dates']}) | {r['per100']:.1f} | "
                   f"{100 * r['risk']:.2f} | {r['win']:.0f} | {r['avg']:+.2f} | {r['net']:+.1f} |")
    for r in rows:
        if "total" not in r:
            out.append(f"| `{r['name']}` | not scored | {r['murphy']} | "
                       f"{'not in the intraday replay' if r['kind'] == 'swing' else 'no trades'} "
                       "| | | | | | | | |")
    big = [r for r in done if r["n"] >= 10]
    out += ["", f"Rank correlation with avg net R, bots with >= 10 trades (n={len(big)}): "
            + ", ".join(f"{lab} {spearman([r[k] for r in big], [r['avg'] for r in big]):+.2f}"
                        for lab, k in (("total", "total"), ("Murphy", "murphy"),
                                       ("often + low risk", "fr")))]
    if tiny:
        out += ["", f"Left out of win % and net R (stop under {100 * TINY_STOP:.2f}% away):"]
        out += [f"- {x}" for x in tiny]
    text = "\n".join(out) + "\n"
    print(text)
    if a.out:
        a.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
