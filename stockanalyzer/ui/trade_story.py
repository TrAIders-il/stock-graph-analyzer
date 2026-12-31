"""One trade, told in full: its numbers, why it opened and closed, its chart, how good the
entry and exit were, and a way into the simulator on the same ticker, bot and day."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from stockanalyzer import dailyreport, tradequality
from stockanalyzer.data.market_session import regular_bars
from stockanalyzer.session import now_et
from stockanalyzer.ui import theme

_REPO = dailyreport._REPOSITORY
CHART_DAYS = 6                  # a longer trade shows its last days
REPLAY_GROUPS = (("bot-gap", "orb"), ("rev-", "rev"), ("bot-", "swing"))


def money(value: float | None) -> str:
    return "–" if value is None or pd.isna(value) else f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def after_costs(fees: float | None, drag: float | None) -> str:
    """What a net profit has already paid. ``drag`` None: a trade booked with its fee only."""
    return f"after {money(fees)} fees" + (f" and {money(drag)} execution" if _known(drag) else "")


def _r(value: float | None) -> str:
    return "–" if value is None or pd.isna(value) else f"{value:+.2f}R"


def _known(value) -> bool:
    return value is not None and not pd.isna(value)


# ----------------------------------------------------------------------------- the simulator
def replay_group(bot: str) -> str | None:
    """The switch on the Replay page that lets this bot trade there; None for manual trades."""
    if bot == "me":
        return None
    return next((group for prefix, group in REPLAY_GROUPS if bot.startswith(prefix)), "setups")


def in_reach(day: date, today: date) -> bool:
    return (today - day).days <= tradequality.YAHOO_DAYS


def open_in_replay(row: dict, day: str) -> None:
    """Button callback: the Replay page on this ticker and day, with this bot trading and
    the real entry and exit drawn on the tape."""
    from replay_scan_page import goto_replay

    ss = st.session_state
    goto_replay(row["ticker"], day)
    group = replay_group(row["bot"])
    ss["rp_bots"] = {g: g == group for g in ("orb", "rev", "swing", "setups")}
    for g in ss["rp_bots"]:
        ss.pop(f"rp_bot_{g}", None)                     # let the switches read rp_bots again
    ss["rp_real"] = {k: row[k] for k in ("ticker", "bot", "entry", "stop", "target", "filled_ts",
                                         "closed_ts", "pnl_usd", "reason")} | {
        "day": day, "exit": row["price"] if row["closed"] else None}
    ss.pop("rp_sess", None)                             # start at the entry even on the same day
    ss["rp_opening"] = f"Opening {row['ticker']} on {day}"
    ss["page"] = "replay"


def _replay_buttons(row: dict) -> None:
    days = [("the entry", row["opened"][:10])]
    if row["closed"] and row["closed"][:10] != row["opened"][:10]:
        days.append(("the exit", row["closed"][:10]))
    today = now_et().date()
    for (what, day), cell in zip(days, st.columns(4)):
        near = in_reach(date.fromisoformat(day), today)
        label = "Watch in the simulator" if len(days) == 1 else f"Simulator: day of {what}"
        cell.button(label, icon=":material/play_circle:", key=f"rr_replay_{what}", disabled=not near,
                    on_click=open_in_replay, args=(row, day),
                    help=f"Replays {row['ticker']} on {day} bar by bar, with the real trade drawn on it."
                    if near else "The simulator only has the last 60 days of 5-minute bars.")


# ----------------------------------------------------------------------------- the chart
@st.cache_data(ttl=1800, max_entries=8, show_spinner="Loading the price chart…")
def _bars(ticker: str) -> pd.DataFrame:
    from stockanalyzer.replay import yf_intraday
    return regular_bars(yf_intraday(ticker, "5m", "60d"))


def _slot(index: pd.DatetimeIndex, ts: float) -> int:
    """Position of the bar that holds ``ts`` (the nearest one inside the frame)."""
    moment = pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(index.tz)
    return min(max(int(index.searchsorted(moment, side="right")) - 1, 0), len(index) - 1)


def story_figure(row: dict, bars: pd.DataFrame, events: list[dict]) -> go.Figure | None:
    """Candles of the days the trade was open, with entry, stop moves, target and exit."""
    first = date.fromisoformat(row["opened"][:10])
    last = date.fromisoformat(row["closed"][:10]) if row["closed"] else first + timedelta(days=30)
    days = sorted({d for d in bars.index.date if first <= d <= last})[-CHART_DAYS:]
    if not days or (days[0] != first and first < bars.index[0].date()):
        return None
    frame = bars[(bars.index.date >= days[0]) & (bars.index.date <= days[-1])]
    p, x = theme.pal(), [t.strftime("%d %b %H:%M") for t in frame.index]
    fig = go.Figure(go.Candlestick(
        x=x, open=frame["open"], high=frame["high"], low=frame["low"], close=frame["close"],
        increasing_line_color=p["up"], decreasing_line_color=p["down"], name=row["ticker"]))
    entered = days[0] == first
    start = _slot(frame.index, row["filled_ts"]) if entered else 0
    end = _slot(frame.index, row["closed_ts"]) if row["closed"] else len(x) - 1
    moves = [e for e in events if e["new_stop"] is not None]
    level = row["init_stop"] or row["stop"]
    xs, ys = [x[start]], [level]
    for e in moves:
        at = x[max(start, min(_slot(frame.index, e["ts"]), end))]
        xs += [at, at]
        ys += [level, e["new_stop"]]
        level = e["new_stop"]
    fig.add_scatter(x=[*xs, x[end]], y=[*ys, level], mode="lines", name="Stop",
                    line=dict(color=p["down"], dash="dot"))
    fig.add_scatter(x=[x[start], x[end]], y=[row["target"]] * 2, mode="lines", name="Target",
                    line=dict(color=p["up"], dash="dot"))
    if entered:
        fig.add_scatter(x=[x[start]], y=[row["entry"]], mode="markers", name="Entry",
                        marker=dict(symbol="triangle-up", size=14, color=p["info"],
                                    line=dict(width=1, color=p["paper"])))
    if row["closed"]:
        fig.add_scatter(x=[x[end]], y=[row["price"]], mode="markers", name="Exit",
                        marker=dict(symbol="x", size=11, color=p["ink"]))
    fig.update_layout(**theme.plotly_layout(
        height=380, margin=dict(l=8, r=8, t=8, b=8), legend=dict(orientation="h", y=1.08),
        xaxis=dict(type="category", nticks=10, showgrid=False, rangeslider=dict(visible=False)),
        yaxis=dict(gridcolor=p["rule"], tickprefix="$")))
    return fig


def _chart(row: dict, events: list[dict]) -> None:
    if not in_reach(date.fromisoformat(row["opened"][:10]), now_et().date()):
        st.caption("No chart: 5-minute bars go back only 60 days.")
        return
    try:
        fig = story_figure(row, _bars(row["ticker"]), events)
    except Exception as exc:
        st.caption(f"The price chart could not be loaded ({type(exc).__name__}).")
        return
    if fig is None:
        st.caption("No 5-minute bars for the days of this trade.")
        return
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


# ----------------------------------------------------------------------------- the quality
def quality_notes(row: dict) -> list[str]:
    """What the measurements say, in plain sentences."""
    notes = []
    if not _known(row.get("best_r")):
        return notes
    if _known(row["best_r_max"]) and row["best_r_max"] - row["best_r"] > 0.1:
        notes.append(f"The best price may have been up to {_r(row['best_r_max'])}: a 5-minute bar does "
                     "not say what happened before the entry or after the exit inside it.")
    if row["closed"] and row["pnl_usd"] <= 0 and row["best_r"] >= 1:
        notes.append(f"It was {_r(row['best_r'])} up at its best and still lost: look at the exit.")
    elif row["closed"] and row["pnl_usd"] <= 0 and row["best_r"] < 0.25:
        notes.append("It never really went our way: look at the entry.")
    if _known(row["after_60_r"]) and abs(row["after_60_r"]) >= 0.5:
        notes.append(f"An hour after the exit the price was {abs(row['after_60_r']):.2f}R "
                     + ("higher: it was closed early." if row["after_60_r"] > 0
                        else "lower: a good time to leave."))
    if _known(row["stop_slip_usd"]) and row["stop_slip_usd"] < 0:
        notes.append(f"The market opened below the stop. A real order would have lost about "
                     f"{money(-row['stop_slip_usd'])} more than the book shows.")
    if _known(row["market_day_pct"]):
        notes.append(f"That day the market (QQQ) moved {row['market_day_pct']:+.2f}%"
                     + (f", and the stock opened {row['gap_pct']:+.2f}% from the close before."
                        if _known(row["gap_pct"]) else "."))
    return notes


def _quality(row: dict) -> None:
    if not row["closed"]:
        return
    if not _known(row.get("best_r")):
        why = row.get("unmeasured")
        st.caption(f"Entry and exit quality: not measured, {why}." if _known(why)
                   else "Entry and exit quality is measured after the market closes.")
        return
    cells = st.columns(4)
    late = row["best_after_min"]
    cells[0].metric("Best reached", _r(row["best_r"]),
                    f"after {late:,.0f} min" if _known(late) else None, delta_color="off",
                    delta_arrow="off")
    cells[1].metric("Worst reached", _r(row["worst_r"]))
    cells[2].metric("Kept of the best move", "–" if not _known(row["kept_pct"])
                    else f"{max(row['kept_pct'], 0):.0f}%")
    cells[3].metric("60 min after exit", _r(row["after_60_r"]))
    for note in quality_notes(row):
        st.markdown(f"- {theme.md(note)}")


def render(user_id: str, row: dict) -> None:
    detail = _REPO.detail(user_id, row["id"]) or {"guidance": None, "failed_checks": None, "events": []}
    st.subheader(f"{row['ticker']} · {row['bot']} · {row['setup']}")
    cells = st.columns(4)
    plain = {"delta_color": "off", "delta_arrow": "off"}
    held = "" if row["closed"] else " so far"
    cells[0].metric(f"Net profit{held}", money(row["pnl_usd"]),
                    after_costs(row["fee_usd"], row["drag_usd"]), **plain)
    cells[1].metric(f"Net %{held}", f"{row['pnl_pct']:+.2f}%" if _known(row["pnl_pct"]) else "–",
                    f"of {money(row['stake'])} invested", **plain)
    cells[2].metric("Entry → exit" if row["closed"] else "Entry → last close",
                    f"{row['entry']:,.2f} → " + (f"{row['price']:,.2f}" if _known(row["price"]) else "–"),
                    f"{row['opened'][5:]} → {row['closed'][5:]} ET" if row["closed"]
                    else f"{row['opened'][5:]} ET, still held", **plain)
    cells[3].metric("Stop / target", f"{row['stop']:,.2f} / {row['target']:,.2f}",
                    _r(row["r"]) if _known(row["r"]) else None, **plain)
    if _known(row["gross_usd"]):
        st.caption(theme.md(f"{money(row['gross_usd'])} before costs. " + (
            "Execution is the modeled spread and slippage." if _known(row["drag_usd"]) else
            "Booked before the execution cost was recorded, so its net does not include one.")))
    _replay_buttons(row)
    _chart(row, detail["events"])
    _quality(row)
    if detail["guidance"]:
        st.markdown(f"**Why it was opened:** {theme.md(detail['guidance'])}")
    if detail["failed_checks"]:
        st.markdown("**Checks that were not met:** "
                    + theme.md(", ".join(map(str, detail["failed_checks"]))))
    if row["closed"]:
        st.markdown(f"**Why it closed:** {str(row['reason']).replace('_', ' ')}, {row['closed']} ET")
    if detail["events"]:
        st.dataframe(pd.DataFrame([{
            "when (ET)": e["at"], "what": e["kind"].replace("_", " "), "price": e["price"],
            "stop before": e["old_stop"], "stop after": e["new_stop"], "why": e["detail"],
        } for e in detail["events"]]), hide_index=True, width="stretch")
