"""Offline research on devel 64ef514. Run from the extracted source root, see README."""
import json
import pickle
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path.cwd()))
from stockanalyzer import costs
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups import SETUPS, harness, double_bottom as db, gap_fill as gf
from stockanalyzer.setups.base import SetupContext, hhmm


def recent(path):
    # Only use trusted local replay bundles. These are Python pickle files.
    hist = pickle.loads(path.read_bytes())
    names = json.loads((path.parent / "fund-names.json").read_text(encoding="utf8"))
    hist["market_i5"] = pickle.loads((path.parent / "QQQ.pkl").read_bytes())["i5"]
    hist["market_sign"] = harness.inverse_sign(names.get(path.stem))
    hist["daily"] = hist["daily"][Timeframe.Y1]
    variants = [(m, c) for m in SETUPS.values() for c in m.VARIANTS]
    rows = []
    for i in range(len(hist["days"])):
        rows.extend(harness.run_day(hist, i, variants, ticker=path.stem))
    print(path.stem, len(hist["days"]), len(rows), flush=True)
    return rows


def archive(arg):
    path, tk = arg
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    bars = pd.read_sql_query(
        "SELECT bar_time, open, high, low, close, volume FROM archived_bars "
        "WHERE ticker=? ORDER BY bar_time", conn, params=(tk,))
    conn.close()
    bars.index = pd.to_datetime(bars.pop("bar_time"), utc=True).dt.tz_convert("America/New_York")
    assert bars.index.is_unique
    bars = harness.regular_bars(bars)
    rows, prev, count = [], None, 0
    for day, s in bars.groupby(bars.index.date):
        if prev is None or not harness.enough_bars(s, pd.Timestamp(day)) or not harness.enough_bars(
                prev, prev.index[0].tz_localize(None).normalize()):
            prev = s
            continue
        count += 1
        pc = float(prev.close.iloc[-1])
        o, h, l, c, v = (s[col].to_numpy(float) for col in bars.columns)
        t = hhmm(s.index)
        # Locate the unique first candidates cheaply, then verify the actual
        # trigger with signal() on its prefix only. No volume repair.
        candidates = []
        bot = db.find_bottoms(h, l, t, db.VARIANTS[0])
        if bot:
            candidates.append((db, db.VARIANTS[2], bot[1] + 1))
            hit = db.find_entry(o, h, l, t, db.VARIANTS[0])
            if hit:
                candidates.extend((db, cfg, hit[0]) for cfg in db.VARIANTS[:2])
        hit = gf.find_entry(o, h, l, c, v, t, pc, gf.VARIANTS[0])
        if hit:
            candidates.append((gf, gf.VARIANTS[0], hit[0]))
        for mod, cfg, j in candidates:
            dec = mod.signal(SetupContext(s.iloc[:j+1], prev, None, pc, None), cfg)
            if not dec.fired or j + 1 >= len(s):
                continue
            outcome = harness.judge(dec, s, j)
            # Delayed-entry sensitivity with original stop/target. Skip stale
            # signals, exit through gaps at the worse open. No re-optimization.
            e = o[j+1]
            delayed = np.nan
            if dec.stop < e < dec.target and costs.entry_check(e, dec.stop, dec.target).ok:
                x = c[-1]
                for k in range(j+1, len(s)):
                    if l[k] <= dec.stop:
                        x = min(o[k], dec.stop)
                        break
                    if h[k] >= dec.target:
                        x = dec.target
                        break
                delayed = 1000 * (x - e - costs.round_trip_cost(e)) / e - 5
            rows.append(dict(ticker=tk, day=str(day), variant=cfg.name, entry=dec.entry,
                             stop=dec.stop, target=dec.target, delayed=delayed,
                             same_bar=(mod is db and j == bot[1]+1), **outcome))
        prev = s
    print(tk, count, len(rows), flush=True)
    return rows


def metrics(g):
    g = g.sort_values(["day", "ticker"])
    daily = g.groupby("day").net.agg(["sum", "size"])
    rng = np.random.default_rng(514)
    idx = rng.integers(len(daily), size=(5000, len(daily)))
    boot = daily["sum"].to_numpy()[idx].sum(1) / daily["size"].to_numpy()[idx].sum(1)
    eq = np.r_[0, daily["sum"].cumsum()]
    best = daily["sum"].idxmax()
    loss = -g.net[g.net < 0].sum()
    out = dict(n=len(g), dates=len(daily), gross=g.gross.mean(), fee_only=g.gross.mean()-5,
               net=g.net.mean(), total=g.net.sum(), win_pct=100*(g.net > 0).mean(),
               pf=g.net[g.net > 0].sum()/loss if loss else np.nan,
               low=np.quantile(boot, .025), high=np.quantile(boot, .975),
               no_best=g.net[g.day != best].mean(), drawdown=(np.maximum.accumulate(eq)-eq).max(),
               double_drag=(g.net-g.drag).mean())
    if "delayed" in g:
        out.update(next_n=g.delayed.count(), next_net=g.delayed.mean(),
                   same_bar=int(g.same_bar.sum()))
    return out


def summarize(df, name):
    df = df.copy()
    df["day"] = pd.to_datetime(df.day)
    df["gross"] = 1000 * df.gross_r * (df.entry-df.stop)/df.entry
    df["drag"] = 1000 * df.entry.map(costs.round_trip_cost)/df.entry
    df["net"] = df.gross - df.drag - costs.ACCOUNT_FEE
    df["pass_fee"] = [costs.entry_check(e, s, t).ok for e,s,t in zip(df.entry, df.stop, df.target)]
    groups = [("all", df[df.pass_fee])]
    if name == "archive":
        groups += [("refused", df[~df.pass_fee])]
        groups += [(str(y), x) for y, x in df[df.pass_fee].groupby(df.day.dt.year)]
        groups += [(tk, x) for tk, x in df[df.pass_fee].groupby("ticker")]
    else:
        assert df.pass_fee.all()
    out = pd.DataFrame([dict(sample=k, bot=b, **metrics(g)) for k, part in groups
                        for b, g in part.groupby("variant")])
    out.round(3).to_csv(name+".csv", index=False)
    print(out.head(8).round(2).to_string(index=False))


if __name__ == "__main__":
    mode, source = sys.argv[1], Path(sys.argv[2])
    with ProcessPoolExecutor(max_workers=4) as pool:
        if mode == "recent":
            inputs = sorted(p for p in source.glob("*.pkl") if p.stem != "QQQ")
            assert len(inputs) == 12
            result = pool.map(recent, inputs)
        elif mode == "archive":
            result = pool.map(archive, [(source, t) for t in ("NVDA","INTC","SOXL","SNDK")])
        else:
            raise SystemExit("Use recent or archive")
        trades = pd.DataFrame([r for part in result for r in part])
    trades.to_csv(mode+"-details.csv", index=False)
    summarize(trades, mode)
