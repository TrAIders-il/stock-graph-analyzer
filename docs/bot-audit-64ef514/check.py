"""Read-only defect probes. Prints observed behavior on the reviewed commit."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pandas as pd

sys.path.insert(0, str(Path.cwd()))
from scripts import algo_gate as gate, algo_replay_ab as ab
from stockanalyzer import costs, manage, replay, bar_archive, scored_bots, traders
from stockanalyzer.analysis import daycard, asof
from stockanalyzer.setups import reversal
from stockanalyzer.brokers.router import realized_today
from stockanalyzer.portfoliobots import BOTS, seed_state


def row(day="2026-10-20", **kw):
    tr = {"trader":"bot-gap-mgd","setup":"orb","family":"orb","in":"10:10",
          "out":"11:00","entry":100.0,"stop":99.0,"exit":101.0,"r":1.0,
          "pnl_usd":5.0,"stake":1000.0}
    return {("X",day): {"trades":[{**tr, **kw}]}}


print("registered", [t.name for t in traders.registry() if t.live])
print("unclassified", [p for p in [
    "stockanalyzer/"+f+".py" for f in ("costs", "scored_bots", "sectors", "replay_scan",
    "db/repositories/trades", "portfoliobots/rules", "portfoliobots/engine",
    "brokers/router", "etf_links", "bot_switches", "bar_archive")
] if gate._area(p) is None])
bad = {("X","2026-10-20"): {"error":"unavailable","trades":[]}}
for label, a, b in [
        ("error", {}, bad), ("stake", row(), row(stake=2000, pnl_usd=15)),
        ("stop", row(r=0,exit=100), row(r=0,exit=100,stop=98)),
        ("no rows", {}, {}), ("losing addition", {}, row(r=-1,exit=99,pnl_usd=-15))]:
    cmp = ab.compare(a,b)
    print(label, "replay exit", ab.exit_code(cmp), "errors", len(cmp["errors"]),
          "regressions", cmp["regressions"])
print("paired stats", ab.paired_stats([("2026-10-20",1,False),("2026-10-21",1.1,False)]))
a,b = {},{}
for d,v in zip(["2026-10-20","2026-10-21","2026-10-22"],[-5,1,1]):
    a.update(row(d))
    b.update(row(d,r=1+v,exit=101+v,pnl_usd=5+10*v))
cmp = ab.compare(a,b)
print("tail", cmp["book"],cmp["regressions"],cmp["noise"])
print("managed reconstruction",ab.trade_basis(next(iter(row().values()))["trades"][0]))
support,_ = daycard._levels({},100.1,None,100)
card = SimpleNamespace(supports=support,session_low=100,battle_zones=[])
print("one low",support,"votes",reversal._support_confidence(card,100,.4))
print("bad geometry",costs.entry_check(100,101,102))
print("price BE on 10 shares",manage.breakeven_stop(100),
      round(10*(manage.breakeven_stop(100)-100)-costs.ACCOUNT_FEE,2))
print("gap",replay.judge_intraday(pd.DataFrame([dict(open=95,low=94,high=97,close=96)]),
                                  100,99,102,2))
fills=[SimpleNamespace(symbol="X",side=s,qty=q,price=p,commission=0)
       for s,q,p in [("buy",10,100),("sell",10,96),("buy",1,95)]]
print("loss before/after reopening",realized_today(fills[:2]),realized_today(fills))
idx=pd.date_range("2026-10-20 09:30",periods=12,freq="5min",tz=asof.ET)
vol=pd.DataFrame({"volume":[100]*5+[10000]+[300]*6},index=idx)
print("volume prefix/full",bar_archive.repaired_volume(vol[:6]).iloc[5],
      bar_archive.repaired_volume(vol).iloc[5])
if Path("probe.json").exists():
    p=json.loads(Path("probe.json").read_text(encoding="utf8"))
    plans=[v for v in p["plans"].values() if v]
    print("probe",p["errors"],len(plans),p["backtest"]["summary"])
    print("immediate non-GO",sum(x["kind"]=="immediate" and not x["go"] for x in plans))
    print("armed", [t for x in plans for t in x["bots"]])
for name in BOTS:
    s=seed_state(name)
    e=pd.DataFrame(s["equity"])
    print(name,e.day.iloc[0],e.day.iloc[-1],len(e),round(100*(e.equity.iloc[-1]/s["start_cash"]-1),2),
          round(100*(e.equity/e.equity.cummax()-1).min(),2), "SPY",
          round(100*(e.spy.iloc[-1]/e.spy.iloc[0]-1),2))
if len(sys.argv)>1:
    import pickle
    # Trusted local project bundle only.
    h=pickle.loads((Path(sys.argv[1])/"AMD.pkl").read_bytes())
    t=pd.Timestamp("2026-12-23 09:45",tz=asof.ET)
    for df in (h["i30"],scored_bots._half_hours(h["i5"],h["i30"],t+pd.Timedelta(minutes=5))):
        print("09:45 replay vs reconstructed",asof.asof_intraday(df,t,5).iloc[-1].to_dict())
