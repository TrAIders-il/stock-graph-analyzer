"""Tables from trades.csv (see lock_screen.py for the rules set beforehand)."""
from pathlib import Path

import numpy as np
import pandas as pd

T = pd.read_csv(Path(__file__).parent / "trades.csv")
T["set"] = np.where(T.src == "new", "C new tickers 60d", np.where(T.day < "2024", "A pick <2024", "B holdout 2024+"))
for name, g in T.groupby("set"):
    w = g.pivot_table(index=["ticker", "day"], columns="exit", values="r")
    print(f"\n== {name}: {len(w)} entries, {w.index.get_level_values(1).nunique()} dates")
    for x in ("fixed", "mgd", "lock", "lock-run", "half", "half-run"):
        d = (w[x] - w["mgd"]).groupby("day").mean()
        q = g[g.exit == x]
        t = d.mean() / (d.std() / len(d) ** .5) if d.std() else 0
        print(f"{x:9} win {100 * (q.usd > 0).mean():3.0f}%  avgR {q.r.mean():+.3f}  totR {q.r.sum():+7.1f}  "
              f"$/trade {q.usd.mean():+6.2f}  d vs mgd {d.mean():+.3f} (t {t:+.2f}, no best day "
              f"{d.drop(d.idxmax()).mean():+.3f})  {q.why.value_counts().to_dict()}")
