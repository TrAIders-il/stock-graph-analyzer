"""The Reports page over a range of days: pick dates and filters, then look from any side.

``rangereport`` holds every number; this module only asks for them and draws them. One
section is drawn at a time, so a click never recomputes the others.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from stockanalyzer import dailyreport, traders
from stockanalyzer import rangereport as rr
from stockanalyzer.session import now_et
from stockanalyzer.ui import activity, theme, trade_list
from stockanalyzer.ui.trade_story import after_costs

_REPO = dailyreport._REPOSITORY
_USD = st.column_config.NumberColumn(format="dollar")
_PCT = st.column_config.NumberColumn(format="%+.2f%%")
_INT_PCT = st.column_config.NumberColumn(format="%d%%")
COLUMNS = {
    "net profit $": st.column_config.NumberColumn(format="dollar", help="Closed trades, after fees "
                                                  "and execution cost"),
    "net %": st.column_config.NumberColumn(format="%+.2f%%", help="Net profit out of the money put "
                                           "into the closed trades"),
    "put in $": _USD, "account %": _PCT,
    "with held $": st.column_config.NumberColumn(format="dollar", help="What these days added, "
                                                 "positions still held included"),
    "result $": _USD, "result %": _PCT, "total $": _USD, "fees $": _USD, "P&L $": _USD,
    "before costs $": _USD, "execution $": trade_list.EXECUTION, "fees % of gross": _INT_PCT, "per trade $": _USD, "in range $": _USD, "worst fall $": _USD, "account $": _USD,
    "P&L %": _PCT, "win % (trades)": _INT_PCT, "win % (ideas)": _INT_PCT,
    "won per $1 lost": st.column_config.NumberColumn(
        format="%.2f", help="Money won for every dollar lost. Under 1 loses money."),
    "ideas": st.column_config.NumberColumn(
        help="Different opportunities. Several bots, or two funds on the same share, that took "
             "one signal are one idea."),
    "likely (ideas)": st.column_config.TextColumn(
        help="Where the true win rate of the ideas probably is. Ideas of one day share that "
             "day's market, so many ideas on few days still give a wide range."),
    "judge": st.column_config.TextColumn(
        help=f"Too early: fewer than {rr.MIN_DAYS} different trading days with a closed trade."),
    "day": st.column_config.DateColumn(format="ddd D MMM"),
}


def money(value: float | None) -> str:
    return "–" if value is None else f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def dollars(value: float) -> str:
    return f"{'-' if value < 0 else ''}${abs(value):,.0f}"


def percent(value: float | None) -> str:
    return "–" if value is None else f"{value:+.2f}%"


def grid_format(value: str):
    """How one measure of the two-way table is written."""
    if value.endswith("usd"):
        return dollars
    if value.endswith("pct"):
        return "{:+.2f}%"
    if value == "fee_share":
        return "{:.0f}%"
    return "{:,.2f}" if value in ("avg_r", "profit_factor") else "{:,.0f}"


def likely(m: dict) -> str:
    return "–" if m["win_low"] is None else f"{m['win_low']}-{m['win_high']}%"


def metric_rows(groups: dict[str, dict], label: str, *, account: bool) -> list[dict]:
    """One line per group, best result first. ``account``: each has a $10,000 of its own."""
    return [{
        label: name, "net profit $": m["net_usd"], "net %": m["net_pct"], "closed": m["closed"],
        "win % (trades)": m["win_rate"], "put in $": m["invested_usd"],
        **({"account %": m["range_pct"]} if account else {}), "with held $": m["range_usd"],
        "ideas": m["ideas"], "win % (ideas)": m["idea_win_rate"], "likely (ideas)": likely(m),
        "average R": m["avg_r"], "per trade $": m["avg_usd"],
        "won per $1 lost": m["profit_factor"], "worst fall $": m["worst_fall_usd"],
        "longest losing run": m["longest_losing"], "before costs $": m["gross_usd"],
        "fees $": m["fees_usd"], "execution $": m["drag_usd"], "fees % of gross": m["fee_share"],
        "still held": m["held"],
        "judge": "too early" if m["early"] else "enough days",
    } for name, m in sorted(groups.items(), key=lambda kv: -kv[1]["range_usd"])]


def day_rows(days: list[dict]) -> list[dict]:
    return [{"day": d["day"], "result $": d["usd"], "result %": d["pct"],
             "total $": d["total_usd"], "opened": d["opened"], "closed": d["closed"],
             "won": d["wins"], "best bot": d["best"], "worst bot": d["worst"],
             "missing prices": d["unknown"] or None} for d in reversed(days)]


def cell_colors(table: pd.DataFrame, middle: float):
    """Green above ``middle``, red below it, stronger with distance."""
    up, down = theme.pal()["up"], theme.pal()["down"]
    far = (table - middle).abs().max().max() or 1.0

    def style(value) -> str:
        if pd.isna(value) or value == middle:
            return ""
        strength = 0.08 + 0.42 * min(abs(value - middle) / far, 1.0)
        return f"background-color: {theme._alpha(up if value > middle else down, strength)}"
    return style


def _table(rows, empty: str, **kwargs):
    frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    if frame.empty:
        st.caption(empty)
        return None
    return st.dataframe(frame.dropna(axis=1, how="all"), hide_index=True, width="stretch",
                        column_config=COLUMNS, **kwargs)


def _download(frame: pd.DataFrame, name: str, key: str) -> None:
    if not frame.empty:
        st.download_button("Download (CSV)", frame.to_csv(index=False), f"{name}.csv", "text/csv",
                           icon=":material/download:", key=key)


@st.cache_data(ttl=60, max_entries=16, show_spinner="Reading the trades…")
def _load(user_id: str, start: date, end: date) -> rr.Range:
    return rr.load(start, end, user_id=user_id)


# ----------------------------------------------------------------------------- the bar on top
def _choose_period(today: date) -> tuple[date, date]:
    st.session_state.setdefault("rr_period", "Last 5 days")
    choice = st.segmented_control("Period", rr.PRESETS, key="rr_period",
                                  label_visibility="collapsed") or "Last 5 days"
    if choice != "Custom":
        return rr.preset(choice, today)
    st.session_state.setdefault("rr_dates", rr.preset("Last 30 days", today))
    picked = st.date_input("From, to", max_value=today, key="rr_dates", width=280)
    if len(picked) != 2:                                # only the first day chosen so far
        return (picked[0], picked[0]) if picked else (today, today)
    return picked


def _apply_view(user_id: str) -> None:
    saved = _REPO.views(user_id).get(st.session_state.get("rr_view") or "")
    if saved is None:
        return
    f = rr.Filters.from_dict(saved)
    st.session_state.update(rr_bots=list(f.bots), rr_setups=list(f.setups),
                            rr_tickers=list(f.tickers), rr_kinds=list(f.kinds),
                            rr_result=f.result)
    if saved.get("period") in rr.PRESETS:
        st.session_state["rr_period"] = saved["period"]


def _keep_options(key: str, options: list[str]) -> list[str]:
    """A saved or earlier choice stays chosen even when the range has none of it."""
    return sorted({*options, *st.session_state.get(key, [])})


def _choose_filters(rng: rr.Range) -> rr.Filters:
    def values(column: str) -> list[str]:
        return [] if rng.rows.empty else rng.rows[column].unique().tolist()

    cells = st.columns(5)
    bots = cells[0].multiselect("Bots", _keep_options("rr_bots", values("bot")), key="rr_bots",
                                placeholder="All")
    setups = cells[1].multiselect("Strategies", _keep_options("rr_setups", values("setup")),
                                  key="rr_setups", placeholder="All")
    tickers = cells[2].multiselect("Tickers", _keep_options("rr_tickers", values("ticker")),
                                   key="rr_tickers", placeholder="All")
    kinds = cells[3].multiselect("Kind", list(traders.CATEGORY_LABELS.values()), key="rr_kinds",
                                 placeholder="All")
    result = cells[4].selectbox("Trades", ("all", "won", "lost"), key="rr_result",
                                format_func={"all": "All", "won": "Only won",
                                             "lost": "Only lost"}.get)
    return rr.Filters(tuple(bots), tuple(setups), tuple(tickers), tuple(kinds), result)


def _views(user_id: str, filters: rr.Filters) -> None:
    with st.popover("Saved views", icon=":material/bookmark:"):
        names = list(_REPO.views(user_id))
        if names:
            st.selectbox("Open", names, index=None, key="rr_view", placeholder="Choose a view",
                         on_change=_apply_view, args=(user_id,))
        with st.form("rr_save", border=False, clear_on_submit=True):
            name = st.text_input("Save the current filters as", max_chars=64).strip()
            if st.form_submit_button("Save") and name:
                _REPO.save_view(user_id, name, {**filters.to_dict(),
                                                "period": st.session_state.get("rr_period")})
                st.rerun()
        if (chosen := st.session_state.get("rr_view")) in names and st.button(f"Delete “{chosen}”"):
            _REPO.delete_view(user_id, chosen)
            st.rerun()


# ----------------------------------------------------------------------------- sections
def _headline(now: dict, before: dict) -> None:
    """The bottom line first: the closed trades after costs. Then the accounts, held positions
    included, against as many trading days before."""
    cells = st.columns(6)
    known = bool(before["closed"] or before["held"])
    plain = {"delta_color": "off", "delta_arrow": "off"}
    cells[0].metric("Net profit", money(now["net_usd"]),
                    after_costs(now["net_fees_usd"], None if now["drag_unknown"] == now["closed"] > 0
                                else now["net_drag_usd"]), **plain,
                    help="Closed trades only, after the fee and the modeled execution cost (spread "
                         "and slippage) of every buy and sell." + (
                             f" {now['drag_unknown']} of them were booked before the execution cost "
                             "was recorded and keep the result they had." if now["drag_unknown"] else ""))
    cells[1].metric("Net % of the trades", percent(now["net_pct"]),
                    f"{dollars(now['invested_usd'])} put in", **plain,
                    help="Net profit out of all the money put into the closed trades. The same "
                         "$1,000 used in two trades counts twice.")
    cells[2].metric("Trades won", "–" if now["win_rate"] is None else f"{now['win_rate']}%",
                    f"{now['wins']} of {now['closed']}, {now['held']} still held", **plain)
    cells[3].metric("Out of the accounts", percent(now["range_pct"]), money(now["range_usd"]), **plain,
                    help="Everything these days added, positions still held included, out of a "
                         "$10,000 account per bot.")
    cells[4].metric("Period before", percent(before["range_pct"]) if known else "–",
                    money(before["range_usd"]) if known else None, **plain,
                    help="Out of the accounts, over as many trading days right before.")
    cells[5].metric("Worst fall", money(now["worst_fall_usd"]))


def daily_figure(days: list[dict]) -> go.Figure:
    p = theme.pal()
    x = [d["day"].strftime("%a %d %b") for d in days]
    fig = go.Figure([
        go.Bar(x=x, y=[d["usd"] for d in days], name="Day",
               marker_color=[p["up"] if d["usd"] >= 0 else p["down"] for d in days],
               hovertemplate="%{x}<br>day %{y:$,.2f}<extra></extra>"),
        go.Scatter(x=x, y=[d["total_usd"] for d in days], name="Running total",
                   mode="lines+markers", line=dict(color=p["info"], width=2),
                   hovertemplate="%{x}<br>total %{y:$,.2f}<extra></extra>"),
    ])
    fig.update_layout(**theme.plotly_layout(
        height=300, margin=dict(l=8, r=8, t=8, b=8), legend=dict(orientation="h", y=1.1),
        yaxis=dict(tickformat="$,.0f", gridcolor=p["rule"], zerolinecolor=p["rule2"]),
        xaxis=dict(type="category", showgrid=False, nticks=12)))
    return fig


def _open_day(days: list[dict]) -> None:
    picked = st.session_state["rr_days"].selection.rows
    if picked:
        st.session_state["report_day"] = days[::-1][picked[0]]["day"]
        st.session_state["rr_section"] = "One day"


def _overview(rng: rr.Range, start: date, end: date) -> None:
    st.subheader("Trades")
    st.caption("Click a trade to see its chart, or to replay it in the simulator.")
    trade_list.render(rng.rows, "rr_overview_trades", "No trades with these filters.")
    bots = rr.split(rng, "bot")
    if bots:
        st.subheader("Which bot made it")
        keep = ("bot", "net profit $", "net %", "closed", "win % (trades)", "put in $", "fees $", "execution $",
                "still held")
        _table([{k: line[k] for k in keep} for line in metric_rows(bots, "bot", account=True)], "")
    st.subheader("Day by day")
    days = rr.daily(rng)
    if len(days) > 1:
        st.plotly_chart(daily_figure(days), width="stretch", config={"displayModeBar": False})
    notes = rr.attention(rng)
    if notes:
        st.warning("\n".join(f"- {theme.md(n)}" for n in notes))
    st.caption("Select a day to open its report.")
    _table(day_rows(days), "No trading day in this range.", key="rr_days",
           on_select=lambda: _open_day(days), selection_mode="single-row")
    _download(pd.DataFrame(days), f"days-{start}-{end}", "rr_dl_days")
    for by, title in (("week", "Weeks"), ("month", "Months")):
        lines = rr.periods(days, by)
        if len(lines) > 1:
            st.subheader(title)
            _table([{by: ("from " if by == "week" else "") + p[by], "result $": p["usd"],
                     "result %": p["pct"], "closed": p["closed"], "won": p["wins"],
                     "days up": p["green"], "days down": p["red"]} for p in lines[::-1]], "")
    accounts = rr.portfolios(start, end)
    if accounts:
        st.subheader("Long-term portfolio bots")
        st.caption("Separate \\$100,000 accounts: their % is out of that, and they are not in the "
                   "totals above. The filters do not apply to them.")
        _table([{"bot": a["bot"], "result %": a["pct"], "result $": a["usd"],
                 "account $": a["account_usd"], "closed": len(a["closed"]), "won": a["wins"],
                 "prices of": a["prices_of"]} for a in accounts], "")


def _groups(rng: rr.Range, dimension: str, name: str) -> None:
    label = rr.DIMENSIONS[dimension].lower()
    groups = rr.split(rng, dimension)
    old = [name for name in groups if name in traders.RETIRED] if dimension == "bot" else []
    if old and not st.toggle(f"Show {len(old)} retired bots", key="rr_retired",
                             help="They are always part of the totals above."):
        groups = {k: v for k, v in groups.items() if k not in old}
    rows = metric_rows(groups, label, account=dimension == "bot")
    _table(rows, "No trades with these filters.")
    if rows:
        st.caption("Win rate ranges are judged per idea, because several bots can take one plan. "
                   "“Too early” lines can still turn around: don't pick a winner from them.")
        _download(pd.DataFrame(rows), name, f"rr_dl_{dimension}")


def _tickers(rng: rr.Range) -> None:
    _groups(rng, "ticker", "tickers")
    table = rr.grid(rng, "ticker", "bot", "range_usd")
    if not table.empty and table.shape[1] > 1:
        st.subheader("Ticker by bot")
        st.dataframe(table.style.map(cell_colors(table, 0.0)).format(dollars, na_rep=""),
                     width="stretch")


def _explore(rng: rr.Range) -> None:
    cells = st.columns(3)
    names = rr.DIMENSIONS.get
    down = cells[0].selectbox("Rows", rr.DIMENSIONS, index=1, format_func=names, key="rr_down")
    across = cells[1].selectbox("Columns", ["none", *(d for d in rr.DIMENSIONS if d != down)],
                                format_func=lambda d: "None" if d == "none" else names(d),
                                key="rr_across")
    if across == "none":
        cells[2].selectbox("Number", ["All of them"], disabled=True, key="rr_measure_off")
        _groups(rng, down, f"by-{down}")
        return
    value = cells[2].selectbox("Number", rr.MEASURES, format_func=rr.MEASURES.get, key="rr_measure")
    table = rr.grid(rng, down, across, value)
    if table.empty:
        st.caption("No trades with these filters.")
        return
    middle = {"range_usd": 0.0, "range_pct": 0.0, "avg_r": 0.0, "win_rate": 50.0, "idea_win_rate": 50.0, "profit_factor": 1.0}.get(value)
    shown = table.style.format(grid_format(value), na_rep="")
    st.dataframe(shown.map(cell_colors(table, middle)) if middle is not None else shown,
                 width="stretch")
    if value == "range_pct":
        st.caption("Out of a \\$10,000 account for each bot that traded in that cell.")
    counts = rr.grid(rng, down, across, "closed")
    with st.expander("How many closed trades are behind each cell"):
        st.dataframe(counts.style.format("{:,.0f}", na_rep=""), width="stretch")
    _download(table.reset_index(names=down), f"{down}-by-{across}", "rr_dl_grid")


def quality_rows(groups: dict[str, dict], label: str) -> list[dict]:
    return [{
        label: name, "measured": m["measured"], "best reached R": m["best_r"],
        "worst reached R": m["worst_r"], "result R": m["avg_r"],
        "min to best": m["best_after_min"], "min held": m["held_min"],
        "30 min after exit R": m["after_30_r"], "60 min after exit R": m["after_60_r"],
        "at the close R": m["after_close_r"], "worse stop fills $": m["stop_slip_usd"],
    } for name, m in groups.items() if m["measured"]]


def _quality(rng: rr.Range) -> None:
    choices = ("bot", "setup", "ticker", "market", "gap", "volume", "entry_time")
    by = st.selectbox("Split by", choices, format_func=rr.DIMENSIONS.get, key="rr_quality", width=240)
    total = rr.measure(rng.rows, rng.ledger)
    st.caption(f"Averages per closed trade; {total['measured']} of {total['closed']} could be measured "
               "from 5-minute bars.")
    rows = quality_rows(rr.split(rng, by), rr.DIMENSIONS[by].lower())
    if not rows:
        st.info("No measured trades in this range. Trades are measured after the market closes, "
                "back to 60 days.")
        return
    _table(rows, "")
    st.markdown("""
- **Best reached well above the result:** the entries work, the exits give it back.
- **Best reached near zero:** the entries are the problem.
- **After the exit above zero:** the price kept going up, so it was sold early. Below zero: a good exit.
- **Worse stop fills:** what real orders would have lost on top, because the price opened below the stop.
""".replace("$", "\\$"))
    _download(pd.DataFrame(rows), f"quality-by-{by}", "rr_dl_quality")


def _trades(rng: rr.Range, name: str) -> None:
    st.caption("Click a trade to see its chart. “In range” is the part of its result that belongs "
               "to these days.")
    trade_list.render(rng.rows, "rr_trades", "No trades with these filters.",
                      {"range_usd": "in range $", "r": "R", "best_r": "best R",
                       "after_60_r": "after 60 min R"})
    _download(rng.rows, name, "rr_dl_trades")


_KEPT = ("rr_period", "rr_dates", "rr_bots", "rr_setups", "rr_tickers", "rr_kinds", "rr_result",
         "rr_down", "rr_across", "rr_measure", "rr_retired",
         "rr_quality", "report_day")


def keep_choices() -> None:
    """Streamlit forgets a widget that is not drawn; hold the choices between sections."""
    for key in _KEPT:
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


SECTIONS = ("Overview", "Trades", "Bots", "Tickers", "Explore", "Quality", "Not traded", "Health")


def render_range(user_id: str, section: str) -> None:
    today = now_et().date()
    start, end = _choose_period(today)
    whole = _load(user_id, start, end)
    filters = _choose_filters(whole)
    rng = whole.filtered(filters)
    left, right = st.columns([5, 1])
    days = rr.sessions(start, end)
    left.caption(f"{start:%a %d %b %Y} to {end:%a %d %b %Y}: {len(days)} trading days. Each bot is "
                 f"a \\${dailyreport.ACCOUNT_USD:,.0f} portfolio; the total is out of the "
                 f"{0 if rng.rows.empty else rng.rows['bot'].nunique()} that held or traded.")
    with right:
        _views(user_id, filters)
    if section == "Not traded":
        activity.render_not_traded(user_id, start, end, filters)
        return
    if section == "Health":
        activity.render_health(user_id, start, end, whole)
        return
    before = _load(user_id, *rr.previous_period(start, end)).filtered(filters)
    _headline(rr.measure(rng.rows, rng.ledger), rr.measure(before.rows, before.ledger))
    if section == "Overview":
        _overview(rng, start, end)
    elif section == "Bots":
        _groups(rng, "bot", "bots")
    elif section == "Tickers":
        _tickers(rng)
    elif section == "Explore":
        _explore(rng)
    elif section == "Quality":
        _quality(rng)
    else:
        _trades(rng, f"trades-{start}-{end}")
