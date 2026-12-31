"""Five-session smoke test plus a 30-minute input audit. Use only trusted bundles."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys
import json
import pickle
import hashlib
import pandas as pd

sys.path.insert(0, str(Path.cwd()))
from scripts.algo_replay_ab import worker
from stockanalyzer.data.market_session import regular_bars


def run(path):
    name = path.stem
    hist = pickle.loads(path.read_bytes())
    bars = regular_bars(hist["i5"])
    b = bars.between_time("09:45", "15:55")
    starts = b.index.floor("30min")
    future = (starts + pd.Timedelta(minutes=30) > b.index + pd.Timedelta(minutes=5))
    available = starts.isin(hist["i30"].index)
    x = hist["i30"].close.reindex(starts).to_numpy()
    diff = (abs(b.close.to_numpy() - x) > .0001) & available & future
    output = Path("audit-" + name + ".json")
    worker(Path.cwd(), path.parent, output, "2026-12-18", "2026-12-24", name, False)
    rows = json.loads(output.read_text(encoding="utf8"))["rows"]
    print(name, len(rows), flush=True)
    return dict(symbol=name, bundle_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                bars=len(b), unfinished=int((available & future).sum()),
                different=int(diff.sum()), days=len(rows), errors=sum(bool(r.get("error")) for r in rows),
                parity_diffs=sum(len(r.get("parity", [])) for r in rows)), rows


if __name__ == "__main__":
    src = Path(sys.argv[1])
    paths = sorted(f for f in src.glob("*.pkl") if f.stem != "QQQ")
    with ProcessPoolExecutor(max_workers=5) as pool:
        meta, rows = zip(*pool.map(run, paths))
    pd.DataFrame(meta).to_csv("coverage.csv", index=False)
    for f in ("QQQ.pkl", "fund-names.json"):
        print(f, hashlib.sha256((src/f).read_bytes()).hexdigest())
    print(pd.DataFrame(meta).sum(numeric_only=True))
    trades = pd.DataFrame([dict(t, day=r["day"], ticker=r["ticker"]) for batch in rows
                           for r in batch for t in r["trades"] if t["family"] != "setups"])
    if len(trades):
        print(trades.groupby("trader").agg(n=("r","size"), dates=("day","nunique"),
                                         pnl=("pnl_usd","sum"), r=("r","sum")))
        trades.to_csv("smoke-trades.csv", index=False)
