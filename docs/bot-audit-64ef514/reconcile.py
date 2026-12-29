"""Additional read-only sensitivity checks using measure.py's detail file."""
from measure import Path, sys, pd, json, costs, summarize
from stockanalyzer import etf_links
from stockanalyzer.brokers.router import plan_qty

src = Path(sys.argv[1])
names = json.loads((src/"fund-names.json").read_text(encoding="utf8"))
links = [x for key in names if (x := etf_links.detect(key, lambda _,key=key: names[key]))]
print("links",links)
d = pd.read_csv("recent-details.csv")
print("unresolved", d[d.status=="open"][["ticker","day","t","variant"]].to_string(index=False))
d = d[d.status!="open"].copy()
d["qty"] = [plan_qty(1000,e,300) for e in d.entry]
d["pass300"] = [q>0 and costs.entry_check(e,s,t,q*e).ok
                for e,s,t,q in zip(d.entry,d.stop,d.target,d.qty)]
d["overlay"] = False
for _,g in d.groupby("day"):
    trades = [{"trader":t.variant,"ticker":t.ticker,"in":t.t,"out":t.exit_t}
              for t in g.itertuples()]
    d.loc[g.index[etf_links.blocked_trades(trades,links)],"overlay"] = True
print(d.groupby("variant").agg(closed=("day","size"),eligible300=("pass300","sum"),
                              overlay_removed=("overlay","sum")))
summarize(d, "closed")
summarize(d[~d.overlay], "linked")
print("Same-day overlap")
a = set(zip(d[d.variant=="xfade-dbl-bottom"].ticker,d[d.variant=="xfade-dbl-bottom"].day))
b = set(zip(d[d.variant=="xfade-early-1r"].ticker,d[d.variant=="xfade-early-1r"].day))
print(len(a&b),len(a|b))
