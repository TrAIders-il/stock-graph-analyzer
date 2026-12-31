"""The Reports page: a range of days (``ui.range_reports``) or one trading day. Read-only.

``dailyreport`` holds the numbers; the pure helpers here only shape them into tables.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from stockanalyzer import costs, dailyreport, traders
from stockanalyzer.bar_archive import last_finished_session
from stockanalyzer.session import now_et
from stockanalyzer.ui import range_reports, trade_list
from stockanalyzer.ui.trade_story import after_costs

_USD = st.column_config.NumberColumn(format="dollar")
_COLUMNS = {
    "realized $": _USD, "open P&L $": _USD, "fees $": _USD, "execution $": trade_list.EXECUTION,
    "P&L $": _USD,
    "account $": _USD, "invested $": _USD,
    "day $": _USD, "money traded $": _USD, "most in use $": _USD,
    "day %": st.column_config.NumberColumn(
        format="%+.2f%%", help="Day result out of a $10,000 account per bot"),
    "% of traded": st.column_config.NumberColumn(
        format="%+.2f%%", help="Day result out of the money put into the day's positions"),
    "win %": st.column_config.NumberColumn(format="%d%%"),
    "since start %": st.column_config.NumberColumn(format="%+.2f%%"),
    "P&L %": st.column_config.NumberColumn(format="%.2f%%"),
}


def money(value: float) -> str:
    return f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def percent(value: float | None) -> str:
    return "–" if value is None else f"{value:+.2f}%"


def group_rows(groups: dict[str, dict], label: str) -> list[dict]:
    """One line per bot (or ticker), best day first. A ticker has no account of its own."""
    return [{label: name, **({} if label == "ticker" else {"day %": t["day_pct"]}),
             "day $": t["day_usd"], "% of traded": t["traded_pct"],
             "money traded $": t["traded_usd"], "opened": t["opened"], "closed": t["closed"],
             "win %": t["win_rate"], "realized $": t["realized_usd"], "R": t["realized_r"],
             "fees $": t["fees_usd"], "execution $": t.get("drag_usd"), "still held": t["held"],
             "open P&L $": (None if t["held"] and t["unpriced"] == t["held"]
                            else t["unrealized_usd"]),
             "most in use $": t["peak_usd"]}
            for name, t in sorted(groups.items(), key=lambda kv: (
                -(kv[1]["day_usd"] or 0), -kv[1]["realized_usd"]))]


def portfolio_rows(portfolios: list[dict]) -> list[dict]:
    """Only the accounts that already have this day; the page names the others."""
    return [{"bot": p["bot"], "day %": p["day_pct"], "day $": p["day_usd"],
             "account $": p["value_usd"], "since start %": p["total_pct"],
             "opened": p["opened"], "closed": len(p["closed"]),
             "realized $": p["realized_usd"], "still held": p["held"]}
            for p in portfolios if p["day_usd"] is not None]


def portfolio_closed_rows(portfolios: list[dict]) -> list[dict]:
    return [{"ticker": t["ticker"], "bot": t["bot"], "opened": t["opened"], "days": t["days_held"],
             "invested $": t["stake"], "P&L $": t["pnl_usd"], "P&L %": t["pnl_pct"],
             "why closed": t["reason"]} for p in portfolios for t in p["closed"]]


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


def _portfolios(portfolios: list[dict]) -> None:
    if not portfolios:
        return
    st.subheader("Long-term portfolio bots")
    st.caption("Separate \\$100,000 accounts, not in the totals above. Day % is the change of the "
               "whole account that day, out of the \\$100,000 it started with. They pay the order "
               "fee; spread and slippage are not modeled for them.")
    rows = portfolio_rows(portfolios)
    if rows:
        _table(rows, "")
    late = [f"{p['bot']} (prices of {p['prices_of']})" for p in portfolios if p["day_usd"] is None]
    if late:
        st.caption(f"No result for this day yet: {', '.join(late)}.")
    if rows:
        _table(portfolio_closed_rows(portfolios), "None of them sold a stock on this day.")


def render_reports(user_id: str) -> None:
    st.header("Reports")
    range_reports.keep_choices()
    st.session_state.setdefault("rr_section", range_reports.SECTIONS[0])
    section = st.segmented_control("Section", (*range_reports.SECTIONS, "One day"),
                                   key="rr_section", label_visibility="collapsed")
    if section == "One day":
        render_day(user_id)
    else:
        range_reports.render_range(user_id, section or range_reports.SECTIONS[0])
    trade_list.show_opened(user_id)


def render_day(user_id: str) -> None:
    last_finished, today = last_finished_session(), now_et().date()
    st.session_state.setdefault("report_day", last_finished)
    day = st.date_input("Trading day (New York)", max_value=today, key="report_day", width=220)
    report = dailyreport.report(day, user_id=user_id)
    st.caption(status_line(report, day, last_finished))

    t = report["totals"]
    if not (t["closed"] or t["opened"] or t["held"]):
        st.info("No trades and no open positions on this day.")
        _portfolios(report["portfolios"])
        return
    closed = pd.DataFrame(report["closed"])
    line = trade_list.net(closed)
    first = st.columns(5)
    first[0].metric("Net profit, closed trades", money(line["usd"] or 0.0),
                    after_costs(line["fees"], None if line["older"] == line["closed"]
                                else line["drag"]), delta_color="off", delta_arrow="off")
    first[1].metric("Net % of those trades", percent(line["pct"]),
                    f"{money(line['invested'])} put in", delta_color="off", delta_arrow="off")
    first[2].metric("Day result", percent(t["day_pct"]),
                    None if t["day_usd"] is None else money(t["day_usd"]),
                    delta_color="off", delta_arrow="off")
    first[3].metric("Out of money traded", percent(t["traded_pct"]),
                    f"{money(t['traded_usd'])} traded", delta_color="off", delta_arrow="off")
    first[4].metric("Bots up / down",
                    f"{sum((b['day_usd'] or 0) > 0 for b in report['bots'].values())} / "
                    f"{sum((b['day_usd'] or 0) < 0 for b in report['bots'].values())}")
    cells = st.columns(4)
    cells[0].metric("Open P&L", "–" if t["unpriced"] == t["held"] and t["held"]
                    else money(t["unrealized_usd"]))
    cells[1].metric("Opened", t["opened"])
    cells[2].metric("Closed", t["closed"],
                    f"{t['wins']} won, {t['losses']} lost" if t["closed"] else None,
                    delta_color="off", delta_arrow="off")
    cells[3].metric("Still held", t["held"])
    notes = [f"Day result: each bot is a {money(dailyreport.ACCOUNT_USD)} portfolio, and the "
             f"total is out of the {len(report['bots'])} that held or traded that day. A "
             "position held overnight counts from the previous close.",
             f"P&L includes commission from {money(costs.ORDER_FEE)} per buy and "
             f"{money(costs.ORDER_FEE)} per sell, {money(t['fees_usd'])} paid this day."]
    if t.get("drag_usd"):
        notes.append("It is also after the modeled spread and slippage of each order: "
                     f"{money(t['drag_usd'])} this day.")
    if older := t.get("drag_unknown", len(report["closed"]) + len(report["held"])):
        notes.append(f"{older} of these trades were booked before that execution cost was "
                     "recorded, and keep the result they had.")
    if t["ideas_closed"] < t["closed"]:
        notes.append(f"Several bots can trade one plan: {t['closed']} closed trades came "
                     f"from {t['ideas_closed']} separate ideas.")
    if t["unpriced"]:
        notes.append("Held positions with no closing price, left out of the open P&L: "
                     f"{t['unpriced']}.")
    if t["day_unknown"]:
        notes.append("Positions left out of the day result because a closing price is "
                     f"missing: {t['day_unknown']}.")
    over = [name for name, b in report["bots"].items() if b["peak_usd"] > b["account_usd"]]
    if over:
        notes.append("Held more than its account at one moment, so its % assumes borrowed "
                     f"money: {', '.join(over)}.")
    st.caption(" ".join(notes).replace("$", "\\$"))

    st.subheader("Closed trades")
    st.caption("Click a trade to see its chart, or to replay it in the simulator.")
    extra = {"day_usd": "day $", "days_held": "days held", "r": "R"}
    trade_list.render(closed, "day_closed", "No trade was closed on this day.", extra)
    st.subheader("Still held")
    trade_list.render(pd.DataFrame(report["held"]), "day_held",
                      "Nothing was held at the end of the day.", extra)

    st.subheader("Bots")
    groups = {traders.CATEGORY_LABELS[c]: v for c, v in report["categories"].items()}
    if len(groups) > 1:
        _table(group_rows(groups, "kind"), "")
    _table(group_rows(report["bots"], "bot"), "")
    _portfolios(report["portfolios"])
    st.subheader("Tickers")
    _table(group_rows(report["tickers"], "ticker"), "")

    st.download_button(
        "Download positions (CSV)", icon=":material/download:",
        data=dailyreport.positions_frame(report).to_csv(index=False),
        file_name=f"trades-{day}.csv", mime="text/csv")
