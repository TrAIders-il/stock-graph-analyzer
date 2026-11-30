"""The Broker page: connect an IBKR account and choose which bots may trade on it.

The radar worker does the talking to IB Gateway (the app container can't reach
it) and writes what it saw to ``broker_status``; this page saves settings and
shows that status. Pure helpers (``status_summary``, ``friendly_detail``,
``account_lines``, ``form_defaults``) hold the logic and are unit-tested.
Nothing here places an order.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from stockanalyzer import brokeraccounts, traders, workerstatus
from stockanalyzer.brokers.config import IBKR_DEFAULT_PORT
from stockanalyzer.ui.info import age_text

_REFRESH = "5s"
STALE_AFTER_S = 180.0       # the worker checks every 60 s; older means it isn't checking


def friendly_detail(detail: str) -> str:
    """Turn a connector message into what to do about it."""
    text = detail or ""
    if "needs ib_async" in text:
        return ("The worker can't load the IBKR library. Install it where the worker runs: "
                "`pip install \".[brokers]\"` (Docker: start with `compose.broker.yaml`).")
    if "not reachable" in text:
        return ("IB Gateway isn't answering. Start IB Gateway (or the `ib-gateway` container), "
                "log in, and approve the login on IBKR Mobile. "
                f"Technical detail: {text}")
    if "BROKER_ALLOW_LIVE" in text:
        return "Live mode is switched off on the server (BROKER_ALLOW_LIVE)."
    return text or "No detail."


def status_summary(account: dict | None, status: dict | None,
                   now: datetime | None = None) -> dict:
    """Icon, headline and lines for the connection status box."""
    now = now or datetime.now(timezone.utc)
    if account is None:
        return {"state": "none", "icon": "⚪", "headline": "No broker account connected",
                "lines": ["Fill in the form below and press **Save**."]}
    requested = account.get("check_requested_at")
    if status is None:
        return {"state": "waiting", "icon": "⏳", "headline": "Waiting for the first check",
                "lines": ["The radar worker checks within a few seconds. If this stays, "
                          "the worker isn't running (see 🛰 Background tasks)."]}
    age = (now - status["checked_at"]).total_seconds()
    lines = []
    if requested is not None and requested > status["checked_at"]:
        lines.append("⏳ A new check is on its way…")
    if age > STALE_AFTER_S:
        lines.append(f"⚠ Last check was {age_text(age)}: the worker may be stopped.")
    if status["connected"]:
        return {"state": "connected", "icon": "🟢",
                "headline": f"Connected (checked {age_text(age)})",
                "lines": [status["detail"], *lines] if status["detail"] else lines}
    return {"state": "down", "icon": "🔴", "headline": f"Not connected (checked {age_text(age)})",
            "lines": [friendly_detail(status["detail"]), *lines]}


def account_lines(status: dict | None) -> list[tuple[str, str]]:
    """(label, value) pairs for the account's money, or [] when unknown."""
    acct = (status or {}).get("account")
    if not acct:
        return []
    def usd(v):
        return "–" if v is None else f"${float(v):,.2f}"
    return [("Account", f"{acct.get('account_id') or '?'} ({acct.get('mode', '?')})"),
            ("Cash", usd(acct.get("cash"))),
            ("Settled cash", usd(acct.get("settled_cash"))),
            ("Buying power", usd(acct.get("buying_power"))),
            ("Equity", usd(acct.get("equity")))]


def form_defaults(account: dict | None) -> dict:
    return {**brokeraccounts.DEFAULTS, **(account or {})}


def _bot_label(name: str) -> str:
    return f"{name} · {traders.CATEGORY_LABELS[traders.category_of(name)].split(' (')[0]}"


def _render_status(user_id: str) -> None:
    @st.fragment(run_every=_REFRESH)
    def _box() -> None:
        account = brokeraccounts.get(user_id=user_id)
        status = brokeraccounts.status(user_id=user_id)
        summary = status_summary(account, status)
        st.markdown(f"{summary['icon']} **{summary['headline']}**")
        for line in summary["lines"]:
            st.caption(line)
        money = account_lines(status)
        if money:
            cols = st.columns(len(money))
            for col, (label, value) in zip(cols, money):
                col.metric(label, value)
        if status and status["connected"]:
            pos = status["positions"]
            st.markdown(f"**Positions** ({len(pos)})")
            if pos:
                st.dataframe(pd.DataFrame(pos), hide_index=True, use_container_width=True)
            orders = status["open_orders"]
            st.markdown(f"**Open orders** ({len(orders)})")
            if orders:
                cols = ["client_order_id", "symbol", "side", "qty", "filled_qty", "type",
                        "limit_price", "stop_price", "state"]
                frame = pd.DataFrame(orders)
                st.dataframe(frame[[c for c in cols if c in frame]], hide_index=True,
                             use_container_width=True)

    _box()


def _render_form(user_id: str, is_admin: bool) -> None:
    account = brokeraccounts.get(user_id=user_id)
    d = form_defaults(account)
    live_ok = brokeraccounts.live_allowed(is_admin=is_admin)
    max_cap, loss_cap = brokeraccounts.server_caps()
    env_port = os.environ.get("IBKR_PORT", "").strip()
    env_host = os.environ.get("IBKR_HOST", "127.0.0.1").strip() or "127.0.0.1"
    linkable = [t.name for t in brokeraccounts.linkable_traders()]

    with st.form("broker_account"):
        st.subheader("Connection")
        st.selectbox("Broker", ["ibkr"], format_func=lambda _: "Interactive Brokers (IBKR)",
                     help="Alpaca comes later.")
        modes = ["paper", "live"] if live_ok else ["paper"]
        mode = st.radio("Mode", modes, index=modes.index(d["mode"]) if d["mode"] in modes else 0,
                        horizontal=True,
                        format_func=lambda m: {"paper": "📝 Paper (practice money)",
                                               "live": "💵 Live (real money)"}[m])
        if not live_ok:
            st.caption("Live needs an admin account and `BROKER_ALLOW_LIVE=1` on the server.")
        ibkr_account = st.text_input(
            "IBKR account id (optional)", value=d["ibkr_account"] or "",
            placeholder="DU1234567 for paper, U1234567 for live",
            help="Leave empty to use the first account the Gateway is logged in to.")
        with st.expander("Advanced: where IB Gateway listens"):
            host = st.text_input("Host", value=d["ibkr_host"] or "",
                                 placeholder=f"server default: {env_host}")
            port = st.text_input("Port", value="" if d["ibkr_port"] is None else str(d["ibkr_port"]),
                                 placeholder=f"server default: {env_port or IBKR_DEFAULT_PORT['paper']}"
                                             " (desktop Gateway: paper 4002, live 4001)")
            client_id = st.text_input(
                "API client id", value="" if d["ibkr_client_id"] is None else str(d["ibkr_client_id"]),
                placeholder=f"server default: {os.environ.get('IBKR_CLIENT_ID', '17')}")

        st.subheader("Bots that trade on this account")
        linked = st.multiselect("Linked bots", linkable,
                                default=[t for t in d["linked_traders"] if t in linkable],
                                format_func=_bot_label,
                                help="Each linked bot's virtual trades are copied to this account, "
                                     "sized down to the max order.")
        c1, c2 = st.columns(2)
        max_order = c1.number_input("Max order ($)", min_value=1.0, max_value=float(max_cap),
                                    value=min(float(d["max_order_usd"]), float(max_cap)), step=50.0)
        loss = c2.number_input("Daily loss limit ($)", min_value=1.0, max_value=float(loss_cap),
                               value=min(float(d["daily_loss_limit_usd"]), float(loss_cap)), step=5.0)
        copy_enabled = st.toggle("Copy linked bots' trades to this account",
                                 value=bool(d["copy_enabled"]))
        st.caption("🚧 Order sending arrives in the next release: for now this only saves "
                   "your choice; no order is sent.")
        submitted = st.form_submit_button("💾 Save", type="primary")

    if submitted:
        try:
            brokeraccounts.save(
                {"broker": "ibkr", "mode": mode, "ibkr_account": ibkr_account,
                 "ibkr_host": host, "ibkr_port": port, "ibkr_client_id": client_id,
                 "linked_traders": linked, "max_order_usd": max_order,
                 "daily_loss_limit_usd": loss, "copy_enabled": copy_enabled},
                user_id=user_id, is_admin=is_admin)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.success("Saved. The worker checks the connection within a few seconds.")
            st.rerun()

    if account is not None:
        c1, c2 = st.columns([1, 3])
        if c1.button("🔄 Check now"):
            brokeraccounts.request_check(user_id=user_id)
            st.rerun()
        with c2.popover("Disconnect"):
            st.write("Remove this broker account from the app? Your IBKR account and its "
                     "positions are not touched.")
            if st.button("Yes, disconnect", type="primary"):
                brokeraccounts.disconnect(user_id=user_id)
                st.rerun()


def _render_help() -> None:
    with st.expander("How to connect IBKR (first time)"):
        st.markdown(
            "1. Open an IBKR Pro account; a **paper** account comes with it "
            "(Client Portal → Settings → Paper Trading shows its username).\n"
            "2. **This PC:** install IB Gateway, log in with the paper username and approve "
            "the login on IBKR Mobile. **NUC:** put the username in `.env` as `IBKR_USERNAME`, "
            "the password in `secrets/ibkr_password.txt`, and start with `compose.broker.yaml`.\n"
            "3. In IB Gateway: Configure → Settings → API → Settings: enable *ActiveX and Socket "
            "Clients*, untick *Read-Only API*, port **4002** (paper), allow 127.0.0.1.\n"
            "4. Save the form here. The status turns 🟢 with your cash and positions.\n\n"
            "About once a week IBKR asks to approve the login again on IBKR Mobile; until then "
            "the status shows 🔴. Full guide: `docs/brokers.md`.")


def render_broker(user_id: str, *, is_admin: bool) -> None:
    st.header("🏦 Broker")
    st.caption("Connect a broker account and choose which bots may trade on it. The virtual "
               "book stays the record of every bot; the broker gets copies.")
    if workerstatus.health(workerstatus.current(), datetime.now(timezone.utc))[0] == "stale":
        st.warning("The radar worker isn't running, so the connection can't be checked.")
    st.subheader("Status")
    _render_status(user_id)
    _render_form(user_id, is_admin)
    _render_help()
