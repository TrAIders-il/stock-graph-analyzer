"""The Not traded and Health sections of the Reports page: why bots stood aside, and whether
the worker was there to look."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone

import pandas as pd
import streamlit as st

from stockanalyzer import dailyreport as dr
from stockanalyzer import rangereport as rr
from stockanalyzer.data.market_session import regular_end
from stockanalyzer.db.repositories.activity import ActivityRepository
from stockanalyzer.db.repositories.daily_reports import _utc
from stockanalyzer.session import now_et

_REPO = ActivityRepository()
STAGES = {"opened": "Opened a trade", "blocked": "Signal, but blocked", "no_signal": "No signal"}
_RANK = list(STAGES)
NOT_YET = ("Nothing recorded for these days. Collecting starts when the worker runs the version "
           "that records it, and it cannot be rebuilt for earlier days.")


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts, rr._ET).strftime("%H:%M")


def _length(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60}h {minutes % 60:02d}m"


def summarize(rows: list[dict]) -> list[dict]:
    """One line per bot and ticker over the days: how far it got, and what stopped it most."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["bot"], r["ticker"]), []).append(r)
    out = []
    for (bot, ticker), days in groups.items():
        reasons: Counter = Counter()
        for d in days:
            reasons.update(d["counts"])
        best = min((d["stage"] for d in days), key=_RANK.index)
        top = reasons.most_common(1)[0] if reasons else ("", 0)
        out.append({"bot": bot, "ticker": ticker, "days": len(days), "got to": STAGES[best],
                    "days opened": sum(d["stage"] == "opened" for d in days),
                    "days blocked": sum(d["stage"] == "blocked" for d in days),
                    "stopped most by": top[0], "times": top[1],
                    "last reason": days[-1]["reason"], "_rank": _RANK.index(best)})
    out.sort(key=lambda r: (r.pop("_rank"), r["bot"], r["ticker"]))
    return out


def render_not_traded(user_id: str, start: date, end: date, filters: rr.Filters) -> None:
    rows = [r for r in _REPO.decisions(user_id, start, end)
            if (not filters.bots or r["bot"] in filters.bots)
            and (not filters.tickers or r["ticker"] in filters.tickers)]
    st.caption("How close each bot came to a trade on each ticker, and the rule that stopped it. "
               "Only the bot and ticker filters apply here.")
    if not rows:
        st.info(NOT_YET)
        return
    by_bot: dict[str, Counter] = {}
    for r in rows:
        by_bot.setdefault(r["bot"], Counter()).update(r["counts"])
    st.subheader("What stops each bot")
    st.dataframe(pd.DataFrame([
        {"bot": bot, "reason": reason, "scans": n, "share": round(n / sum(counts.values()) * 100)}
        for bot, counts in sorted(by_bot.items()) for reason, n in counts.most_common(3)]),
        hide_index=True, width="stretch",
        column_config={"share": st.column_config.NumberColumn(format="%d%%")})
    st.subheader("By bot and ticker")
    table = pd.DataFrame(summarize(rows))
    st.dataframe(table, hide_index=True, width="stretch")
    st.download_button("Download (CSV)", table.to_csv(index=False), f"not-traded-{start}-{end}.csv",
                       "text/csv", icon=":material/download:", key="rr_dl_not_traded")


def health_rows(sessions: list[dict], start: date, end: date, today: date) -> list[dict]:
    """One line per trading day. ``covered`` is out of the regular session's length."""
    known = {s["day"]: s for s in sessions}
    out = []
    for day in reversed(rr.sessions(start, min(end, today))):
        s = known.get(day)
        if s is None:
            out.append({"day": day, "state": "no record"})
            continue
        close = regular_end(day)
        length = (close.hour * 60 + close.minute - 570) * 60
        covered = min(s["covered_s"] / length, 1.0)
        good = covered >= 0.98 or day == today
        out.append({"day": day, "state": "ok" if good else "gaps", "covered": round(covered * 100),
                    "longest gap": _length(s["longest_gap_s"]), "scans": s["scans"],
                    "failed": s["failures"], "first": _clock(s["first_scan"]),
                    "last": _clock(s["last_scan"]), "version": s["release"]})
    return out


def render_health(user_id: str, start: date, end: date, rng: rr.Range) -> None:
    sessions = _REPO.sessions(start, end)
    st.subheader("The worker")
    if sessions:
        st.dataframe(pd.DataFrame(health_rows(sessions, start, end, now_et().date())),
                     hide_index=True, width="stretch", column_config={
                         "covered": st.column_config.NumberColumn(
                             format="%d%%", help="Part of the trading day the worker was scanning.")})
    else:
        st.info(NOT_YET)
    st.subheader("Missing data")
    closed = rng.rows[rng.rows["closed"].notna()] if not rng.rows.empty else rng.rows
    prices = 0 if rng.rows.empty else int((rng.rows["unknown_days"] > 0).sum())
    st.markdown(f"- Positions with a day without a closing price: **{prices}**")
    if len(closed):
        st.markdown(f"- Closed trades with entry and exit quality measured: "
                    f"**{int(closed['best_r'].notna().sum())}** of {len(closed)}")
        why = closed["unmeasured"].dropna().value_counts()
        for reason, n in why.items():
            st.markdown(f"    - {n}: {reason}")
    st.markdown("- Difference between the days and the trades: "
                f"**\\${rr.mismatch(rng):,.2f}**")
    st.subheader("Bots switched on or off")
    first, last = (datetime.fromtimestamp(ts, timezone.utc)
                   for ts in (dr.day_bounds(start)[0], dr.day_bounds(end)[1]))
    flips = _REPO.switches(user_id, first, last)
    if flips:
        st.dataframe(pd.DataFrame([{
            "when (ET)": _utc(f["at"]).astimezone(rr._ET).strftime("%Y-%m-%d %H:%M"),
            "bot": f["trader"], "switched": "on" if f["enabled"] else "off"} for f in flips]),
            hide_index=True, width="stretch")
    else:
        st.caption("No switch was changed in these days.")
