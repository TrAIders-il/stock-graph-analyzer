"""Observed, paired ETF excursion diagnostic. No order or live input."""
from measure import pd, Path, sys, np, pickle, harness, costs, metrics

folder = Path(sys.argv[1])
pairs = {"SNXX": ("SNDK", 2), "SNDQ": ("SNDK", -2), "NBIZ": ("NBIS", -2)}
rows = []


def sessions(ticker):
    bars = pickle.loads((folder/(ticker+".pkl")).read_bytes())["i5"]
    bars = harness.regular_bars(bars)
    return {day: g.between_time("09:45","15:55") for day,g in bars.groupby(bars.index.date)}


for fund,(stock,lev) in pairs.items():
    ref = sessions(stock)
    obs = []
    for day, f in sessions(fund).items():
        if day not in ref or len(f) == 0:
            continue
        r = ref[day]
        if not (f.index.equals(r.index) and f.index[0].strftime("%H:%M")=="09:45"
                and len(f) == harness.regular_slots(pd.Timestamp(day))-3):
            continue
        x, y = f.open.iloc[0], r.open.iloc[0]
        def first_hit(frame, sign):
            base = frame.open.iloc[0]
            a = np.flatnonzero(frame.high.to_numpy() >= base*1.015)
            b = np.flatnonzero(frame.low.to_numpy() <= base*.985)
            if sign < 0:
                a,b = b,a
            u, d = (z[0] if len(z) else len(frame) for z in (a,b))
            return [u<d,d<u,u==d and u<len(frame),u==d and u==len(frame)]
        fav = f.high.max()/x-1
        adv = 1-f.low.min()/x
        r_up, r_down = r.high.max()/y-1, 1-r.low.min()/y
        rf, ra = (r_up,r_down) if lev>0 else (r_down,r_up)
        err = (f.close.iloc[-1]/x-1) - lev*(r.close.iloc[-1]/y-1)
        obs.append([fav>=.015,adv>=.015,rf>=.015,ra>=.015,
                    min(fav,adv)>=.015, abs(err)*10000, fav*100,adv*100,*first_hit(f, 1),*first_hit(r, lev)])
    a = np.asarray(obs)
    rows.append(dict(fund=fund,root=stock,leverage=lev,days=len(a),up=int(a[:,0].sum()),
                     down=int(a[:,1].sum()),root_favorable=int(a[:,2].sum()),
                     root_adverse=int(a[:,3].sum()),both=int(a[:,4].sum()),
                     median_abs_error_bp=np.median(a[:,5]), median_up_pct=np.median(a[:,6]),
                     median_down_pct=np.median(a[:,7]),
                     **dict(zip(["up_first","down_first","ambiguous","neither","root_fav_first",
                                 "root_adv_first","root_ambiguous","root_neither"],a[:,8:].sum(0).astype(int)))))
pd.DataFrame(rows).round(2).to_csv("excursions.csv",index=False)
d = pd.read_csv("recent-details.csv")
d = d[d.status!="open"].copy()
d["day"] = pd.to_datetime(d.day)
d["gross"] = 1000*d.gross_r*(d.entry-d.stop)/d.entry
d["drag"] = 1000*d.entry.map(costs.round_trip_cost)/d.entry
d["net"] = d.gross - 5 - d.drag
d["group"] = d.ticker.map({"SNXX":"2x long","SNDQ":"2x inverse","NBIZ":"2x inverse"}).fillna("stock")
out = [dict(group=k, bot=v, **metrics(g)) for (k,v),g in d.groupby(["group","variant"])]
pd.DataFrame(out).round(3).to_csv("exposure.csv",index=False)

