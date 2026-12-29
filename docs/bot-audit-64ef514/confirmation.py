"""Exploratory confirmation comparison. No production edits. See README for limitations."""
from measure import db, harness, hhmm, costs, Path, sys, sqlite3, pd, np, summarize


def experiment(path, tk):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        bars = pd.read_sql_query(
            "SELECT bar_time, open, high, low, close, volume FROM archived_bars "
            "WHERE ticker=? ORDER BY bar_time", conn, params=(tk,))
    bars.index = pd.to_datetime(bars.pop("bar_time"), utc=True).dt.tz_convert("America/New_York")
    assert bars.index.is_unique
    bars = harness.regular_bars(bars)
    cfg = db.VARIANTS[0]
    previous_ok = False
    for day, s in bars.groupby(bars.index.date):
        ok = harness.enough_bars(s, pd.Timestamp(day))
        eligible, previous_ok = ok and previous_ok, ok
        if not eligible:
            continue
        o, h, l, c, v = (s[col].to_numpy(float) for col in bars.columns)
        times = hhmm(s.index)
        hit = db.find_bottoms(h, l, times, cfg)
        if not hit:
            continue
        p1, p2, neck, floor = hit
        # A failed base cancels. First close above the neckline only.
        for j in range(p2+1, min(p2+cfg.max_entry_bars+1, len(s)-1)):
            if l[j] < floor:
                break
            if c[j] <= neck:
                continue
            assert db.find_bottoms(h[:j+1], l[:j+1], times[:j+1], cfg) == hit
            entry, stop = o[j+1], floor * (1-db.STOP_BUFFER)
            target = 2*entry-stop
            if entry <= neck or not costs.entry_check(entry, stop, target).ok:
                break
            price = c[-1]
            for k in range(j+1, len(s)):
                if l[k] <= stop:
                    price = min(o[k], stop)
                    break
                if h[k] >= target:
                    price = target
                    break
            row = dict(day=str(day), ticker=tk, entry=entry, stop=stop, target=target,
                       gross_r=(price-entry)/(entry-stop))
            yield dict(row, variant="close")
            if v[j] > np.median(v[max(0,j-12):j]):
                yield dict(row, variant="close-volume")
            break


if __name__ == "__main__":
    frame = pd.DataFrame([row for name in ("NVDA","INTC","SOXL","SNDK")
                          for row in experiment(Path(sys.argv[1]), name)])
    summarize(frame, "confirmation")
    for year, g in frame.groupby(frame.day.str[:4]):
        for bot, sub in g.groupby("variant"):
            net = ((1000 * (sub.entry-sub.stop)*sub.gross_r
                    - 1000 * sub.entry.map(costs.round_trip_cost))/sub.entry - 5)
            print(year, bot, len(sub), round(net.mean(), 3))
