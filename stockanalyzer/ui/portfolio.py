"""The long-term portfolio bots on the Info page (read-only).

Pure helpers (``summary_rows``, ``holding_rows``, ``sold_rows``, ``plan_lines``,
``note_lines``, ``equity_frame``) hold the logic and are unit-tested; ``render_portfolio_bots`` only
draws them. The accounts are written by the portfolio-bots worker, never here.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from stockanalyzer import portfoliobots as pb
from stockanalyzer.portfoliobots import rules

SOLD_ROWS = 10


def _money(x: float) -> str:
    return f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}"


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:+.1f}%"


def max_drop(values: list[float]) -> float:
    """The biggest fall from a high, in % (0 or negative)."""
    peak, worst = float("-inf"), 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, (v / peak - 1) * 100)
    return worst


def summary_rows(accounts: list[dict]) -> list[dict]:
    rows = []
    for a in accounts:
        s = a["state"]
        eq = rules.equity(s)
        e = s.get("equity", [])
        prev = e[-2]["equity"] if len(e) > 1 else s["start_cash"]
        spy = [x["spy"] for x in e if x.get("spy")]
        spy_ret = (spy[-1] / spy[0] - 1) * 100 if len(spy) > 1 else None
        n = (sum(len(p["positions"]) for p in s["parts"].values()) if "parts" in s else len(s["positions"]))
        ret = (eq / s["start_cash"] - 1) * 100
        rows.append({
            "Bot": a["name"], "Since": s["start_day"], "Account": _money(eq), "Return": _pct(ret),
            "SPY same period": _pct(spy_ret),
            "Beat SPY by": _pct(None if spy_ret is None else ret - spy_ret),
            "Last day": _pct((eq / prev - 1) * 100),
            "Biggest drop": _pct(max_drop([x["equity"] for x in e])),
            "Holdings": n, "Closed trades": len(s.get("closed", [])),
            "Prices of": a["last_day"],
        })
    return rows


def holding_rows(state: dict) -> list[dict]:
    eq = rules.equity(state)
    out = []
    if "parts" in state:
        for mkt, part in state["parts"].items():
            k = 0.01 if mkt == "ta" else 1.0              # Tel Aviv prices are agorot
            for p in part["positions"]:
                out.append({"Stock": p["tk"], "Market": pb.MARKET_NAMES[mkt], "Bought": p["buy_day"],
                            "Entry": round(p["entry"] * k, 2), "Last": round(p["last"] * k, 2),
                            "Gain": _pct((p["last"] / p["entry"] - 1) * 100),
                            "Share of account": f"{p['shares'] * p['last_usd'] / eq * 100:.1f}%"})
    else:
        for p in state["positions"]:
            row = {"Stock": p["tk"], "Bought": p["buy_day"], "Entry": round(p["entry"], 2),
                   "Last": round(p.get("last", p["entry"]), 2),
                   "Gain": _pct((p.get("last", p["entry"]) / p["entry"] - 1) * 100),
                   "Share of account": f"{p['shares'] * p.get('last', p['entry']) / eq * 100:.1f}%"}
            if "stop" in p:
                row["Stop"] = round(p["stop"], 2)
                row["Days held"] = p.get("days", 0)
            out.append(row)
    return sorted(out, key=lambda r: -float(r["Share of account"].rstrip("%")))


def sold_rows(state: dict, n: int = SOLD_ROWS) -> list[dict]:
    return [{"Stock": t["tk"], "Bought": t["buy_day"], "Sold": t["sell_day"],
             "Result": _pct(t["pct"]), "P&L": _money(t["pnl"]), "Why": t["why"]}
            for t in state.get("closed", [])[::-1][:n]]


def plan_lines(state: dict) -> list[str]:
    """What the bot will do at the next open."""
    out = []
    plans = ([(pb.MARKET_NAMES[m], pt.get("mom_plan")) for m, pt in state["parts"].items()]
             if "parts" in state else [("", state.get("mom_plan"))])
    for where, mp in plans:
        if not mp:
            continue
        tag = f" ({where})" if where else ""
        if mp["sell"]:
            out.append(f"Selling at the next open{tag}: " + ", ".join(mp["sell"]))
        if mp["buy"]:
            out.append(f"Buying at the next open{tag}: " + ", ".join(mp["buy"]))
    if state.get("plan"):
        out.append("Buying at the next open: " + ", ".join(f"{q['tk']} {_money(q['size'])}" for q in state["plan"]))
    return out


def note_lines(state: dict) -> list[str]:
    """What the account's value rests on besides today's prices."""
    held = ([p for part in state["parts"].values() for p in part["positions"]]
            if "parts" in state else state["positions"])
    out = [f"{p['tk']} did not trade: counted at its price of {p['priced']}, and its orders wait."
           for p in held if p.get("priced")]
    fx = state.get("fx_step")
    if fx:
        out.append(f"On {fx['day']} the Tel Aviv stocks moved from the fixed starting rate to the "
                   f"day's USD/ILS rate ({fx['old']:.4f} to {fx['new']:.4f}). That alone changed the "
                   f"account by {_money(fx['amount'])}; it is not a trading result.")
    return out


def equity_frame(state: dict) -> pd.DataFrame:
    """The account and SPY, both as % since the start."""
    e = pd.DataFrame(state.get("equity", []))
    if e.empty:
        return e
    e = e.set_index(pd.to_datetime(e["day"]))
    out = pd.DataFrame({"Bot %": (e["equity"] / state["start_cash"] - 1) * 100})
    if "spy" in e and e["spy"].notna().any():
        s = e["spy"].dropna()
        out["SPY %"] = (e["spy"] / s.iloc[0] - 1) * 100
    return out


def render_portfolio_bots() -> None:
    st.subheader("Long-term portfolio bots")
    st.caption("$100,000 paper accounts that trade whole stock indexes on daily bars, separate from "
               "the virtual book. Updated after each close by the portfolio-bots worker.")
    try:
        accounts = pb.accounts()
    except Exception:
        st.caption("Portfolio bots not readable right now.")
        return
    if not accounts:
        st.caption("No portfolio bot has run yet.")
        return
    st.dataframe(pd.DataFrame(summary_rows(accounts)), hide_index=True, use_container_width=True)
    for a in accounts:
        s = a["state"]
        with st.expander(f"{a['name']} — {pb.BOTS[a['bot']]['about']}"):
            chart = equity_frame(s)
            if not chart.empty:
                st.line_chart(chart)
            for line in plan_lines(s):
                st.markdown(f"**{line}**")
            for line in note_lines(s):
                st.caption(line.replace("$", "\\$"))
            rows = holding_rows(s)
            if rows:
                st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
            sold = sold_rows(s)
            if sold:
                st.caption(f"Sold (last {len(sold)} of {len(s.get('closed', []))}, newest first)")
                st.dataframe(pd.DataFrame(sold), hide_index=True, use_container_width=True)
