"""The Reports page: one trading day, every bot and ticker. Read-only.

``dailyreport`` holds the numbers; the pure helpers here only shape them into tables.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from stockanalyzer import dailyreport, traders
from stockanalyzer.bar_archive import last_finished_session
from stockanalyzer.session import now_et

_USD = st.column_config.NumberColumn(format="dollar")
_COLUMNS = {
    "realized $": _USD, "open P&L $": _USD, "fees $": _USD, "P&L $": _USD,
    "win %": st.column_config.NumberColumn(format="%d%%"),
    "P&L %": st.column_config.NumberColumn(format="%.2f%%"),
}


def money(value: float) -> str:
    return f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def group_rows(groups: dict[str, dict], label: str) -> list[dict]:
    """One line per bot (or ticker), best realized result first."""
    return [{label: name, "opened": t["opened"], "closed": t["closed"],
             "win %": t["win_rate"], "realized $": t["realized_usd"], "R": t["realized_r"],
             "fees $": t["fees_usd"], "still held": t["held"],
             "open P&L $": (None if t["held"] and t["unpriced"] == t["held"]
                            else t["unrealized_usd"])}
            for name, t in sorted(groups.items(), key=lambda kv: -kv[1]["realized_usd"])]


def position_rows(rows: list[dict]) -> list[dict]:
    return [{"ticker": r["ticker"], "bot": r["bot"], "setup": r["setup"],
             "opened (ET)": r["opened"], "closed (ET)": r["closed"], "days": r["days_held"],
             "entry": r["entry"], "exit / close": r["price"], "P&L $": r["pnl_usd"],
             "P&L %": r["pnl_pct"], "R": r["r"],
             "why closed": r["reason"] and r["reason"].replace("_", " ")} for r in rows]


def status_line(report: dict, day: date, last_finished: date) -> str:
    at = report["updated_at"]
    if at is not None:
        when = pd.Timestamp(at).tz_convert(dailyreport.ET).strftime("%Y-%m-%d %H:%M")
        return f"Final report, saved {when} ET by release {report['release']}."
    if day > last_finished:
        return ("The day is not finished: this is the book so far. The final report, with "
                "closing prices, is saved about 30 minutes after the close.")
    return ("No saved report for this day. Trades come from the book; positions held that "
            "evening have no closing price.")


def _table(rows: list[dict], empty: str) -> None:
    if not rows:
        st.caption(empty)
        return
    frame = pd.DataFrame(rows).dropna(axis=1, how="all")
    st.dataframe(frame, hide_index=True, use_container_width=True, column_config=_COLUMNS)


def render_reports(user_id: str) -> None:
    st.header("Daily report")
    last_finished, today = last_finished_session(), now_et().date()
    day = st.date_input("Trading day (New York)", value=last_finished, max_value=today,
                        key="report_day", width=220)
    report = dailyreport.report(day, user_id=user_id)
    st.caption(status_line(report, day, last_finished))

    t = report["totals"]
    if not (t["closed"] or t["opened"] or t["held"]):
        st.info("No trades and no open positions on this day.")
        return
    cells = st.columns(5)
    cells[0].metric("Realized", money(t["realized_usd"]), f"{t['realized_r']:+.2f}R",
                    delta_color="off", delta_arrow="off")
    cells[1].metric("Open P&L", "–" if t["unpriced"] == t["held"] and t["held"]
                    else money(t["unrealized_usd"]))
    cells[2].metric("Opened", t["opened"])
    cells[3].metric("Closed", t["closed"],
                    f"{t['wins']} won, {t['losses']} lost" if t["closed"] else None,
                    delta_color="off", delta_arrow="off")
    cells[4].metric("Still held", t["held"])
    notes = [f"P&L is after fees ({money(t['fees_usd'])} on closed trades)."]
    if t["ideas_closed"] < t["closed"]:
        notes.append(f"Several bots can trade one plan: {t['closed']} closed trades came "
                     f"from {t['ideas_closed']} separate ideas.")
    if t["unpriced"]:
        notes.append("Held positions with no closing price, left out of the open P&L: "
                     f"{t['unpriced']}.")
    st.caption(" ".join(notes))

    st.subheader("Bots")
    groups = {traders.CATEGORY_LABELS[c]: v for c, v in report["categories"].items()}
    if len(groups) > 1:
        _table(group_rows(groups, "kind"), "")
    _table(group_rows(report["bots"], "bot"), "")
    st.subheader("Tickers")
    _table(group_rows(report["tickers"], "ticker"), "")

    carried = [r for r in report["closed"] if r["carried"]]
    st.subheader("Closed: held from earlier days")
    _table(position_rows(carried), "No position from an earlier day was closed.")
    st.subheader("Closed: opened the same day")
    _table(position_rows([r for r in report["closed"] if not r["carried"]]),
           "No same-day trade was closed.")
    st.subheader("Still held")
    _table(position_rows(report["held"]), "Nothing was held at the end of the day.")

    st.download_button(
        "Download positions (CSV)", icon=":material/download:",
        data=pd.DataFrame(report["closed"] + report["held"]).to_csv(index=False),
        file_name=f"trades-{day}.csv", mime="text/csv")
