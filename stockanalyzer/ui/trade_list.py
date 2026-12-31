"""The list of trades, the same on every report: what each one made after its costs, in $ and out
of the money put into it. A click on any cell opens that trade with its chart."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from stockanalyzer import costs, rangereport
from stockanalyzer.ui import theme, trade_story

NET, NET_PCT = "net profit $", "net %"
_USD = st.column_config.NumberColumn(format="dollar")
_PRICE = st.column_config.NumberColumn(format="%.2f")
EXECUTION = st.column_config.NumberColumn(
    format="dollar", help=f"Modeled spread and slippage of the buy and the sell: "
    f"${costs.PER_SHARE:.2f} a share or {costs.BPS / 100:.2f}% of the price, whichever is more. "
    "Empty for trades booked before it was recorded.")
_PAID = {costs.MODELED: "fee + execution", costs.FEE_ONLY: "fee only", costs.NO_COSTS: "none"}
COLUMNS = {
    "open": st.column_config.TextColumn("", width=80),
    NET: st.column_config.NumberColumn(format="dollar", help="What the trade made after the fee "
                                       "and the execution cost of its buy and its sell"),
    NET_PCT: st.column_config.NumberColumn(format="%+.2f%%", help="Net profit out of the money put "
                                           "into the trade"),
    "invested $": _USD, "before costs $": _USD, "fees $": _USD, "execution $": EXECUTION,
    "day $": _USD, "in range $": _USD,
    "costs in net": st.column_config.TextColumn(help="Which costs the net profit has paid. Older "
                                                "trades keep the result they were booked with."),
    "entry": _PRICE, "exit / last": _PRICE,
}
_OPEN = "tl_open"


def net(rows: pd.DataFrame) -> dict:
    """The bottom line of the closed trades: their profit after costs, and that out of all the
    money put into them (each trade counts, so $1,000 used twice is $2,000). ``older``: trades
    booked without an execution cost, so ``drag`` does not cover them."""
    closed = rows if rows.empty else rows[rows["closed"].notna()]
    if closed.empty:
        return {"closed": 0, "won": 0, "usd": None, "pct": None, "invested": 0.0, "fees": 0.0,
                "drag": 0.0, "older": 0}
    drag = _column(closed, "drag_usd").astype(float)
    usd, invested = float(closed["pnl_usd"].sum()), float(closed["stake"].sum())
    return {"closed": len(closed), "won": int((closed["pnl_usd"] > 0).sum()), "usd": round(usd, 2),
            "pct": round(usd / invested * 100, 2) if invested else None,
            "invested": round(invested, 2), "fees": round(float(closed["fee_usd"].sum()), 2),
            "drag": round(float(drag.sum()), 2), "older": int(drag.isna().sum())}


def _column(rows: pd.DataFrame, name: str) -> pd.Series:
    """A saved daily report from before execution costs has no such column: unknown."""
    return rows[name] if name in rows else pd.Series(None, index=rows.index, dtype=object)


def table(rows: pd.DataFrame, more: dict[str, str] | None = None) -> pd.DataFrame:
    """One line per trade, newest first. ``more``: extra columns, {column of rows: its name}."""
    if rows.empty:
        return pd.DataFrame()
    rows = rows.assign(_last=rows["closed"].fillna("9999")).sort_values(["_last", "opened"],
                                                                        ascending=False)
    state = ["open" if pd.isna(c) else "won" if p > 0 else "lost"
             for c, p in zip(rows["closed"], rows["pnl_usd"])]
    out = pd.DataFrame({
        "open": "📈 View", "ticker": rows["ticker"], "bot": rows["bot"], "result": state,
        NET: rows["pnl_usd"].astype(float), NET_PCT: rows["pnl_pct"].astype(float),
        "invested $": rows["stake"], "before costs $": _column(rows, "gross_usd").astype(float),
        "fees $": rows["fee_usd"], "execution $": _column(rows, "drag_usd").astype(float),
        "opened (ET)": rows["opened"], "closed (ET)": rows["closed"],
        "entry": rows["entry"], "exit / last": rows["price"], "strategy": rows["setup"],
        "why closed": rows["reason"].where(rows["closed"].notna()).str.replace("_", " "),
        **{name: rows[column] for column, name in (more or {}).items()},
        "costs in net": _column(rows, "cost_basis").map(_PAID),
        "id": rows["id"],
    })
    return out.reset_index(drop=True)


def _color(value) -> str:
    if pd.isna(value) or value == 0:
        return ""
    return f"color: {theme.pal()['up' if value > 0 else 'down']}; font-weight: 600"


def _clicked(key: str, ids: list[str]) -> None:
    cells = st.session_state[key].selection.cells
    if cells and cells[0][0] < len(ids):
        st.session_state[_OPEN] = ids[cells[0][0]]
        # let go of the cell, or a second click on it would do nothing
        st.session_state[key] = {"selection": {"rows": [], "columns": [], "cells": []}}


def render(rows: pd.DataFrame, key: str, empty: str, more: dict[str, str] | None = None) -> None:
    """Draw the list. The page calls ``show_opened`` once, after its last list."""
    frame = table(rows, more)
    if frame.empty:
        st.caption(empty)
        return
    ids = frame.pop("id").tolist()
    frame = frame.dropna(axis=1, how="all")
    colored = [c for c in (NET, NET_PCT) if c in frame]
    st.dataframe(frame.style.map(_color, subset=colored) if colored else frame, hide_index=True,
                 width="stretch", column_config=COLUMNS, key=key, selection_mode="single-cell",
                 on_select=lambda: _clicked(key, ids))


@st.dialog("Trade", width="large")
def _dialog(user_id: str, trade_id: str) -> None:
    if st.session_state.get("page") == "replay":        # its simulator button was pressed
        st.rerun()
    row = rangereport.one(trade_id, user_id=user_id)
    if row is None:
        st.info("This trade is no longer in the book.")
        return
    trade_story.render(user_id, row)


def show_opened(user_id: str) -> None:
    """Open the trade that was just clicked, once."""
    if trade_id := st.session_state.pop(_OPEN, None):
        _dialog(user_id, trade_id)
