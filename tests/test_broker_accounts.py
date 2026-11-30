"""Broker page backend: saved accounts, settings built from them, the worker's poller,
and the page's pure helpers. No real broker: SimBroker and small fakes only."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from stockanalyzer import brokeraccounts
from stockanalyzer.brokers import BrokerConfigError, BrokerUnavailable, Health
from stockanalyzer.brokers.config import BrokerSettings, RouterSettings
from stockanalyzer.brokers.poller import BrokerPoller, poller_thread, snapshot
from stockanalyzer.brokers.sim import SimBroker
from stockanalyzer.ui import broker as page

T0 = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
LIVE_BOT = brokeraccounts.linkable_traders()[0].name


# ---- validation ------------------------------------------------------------
def test_validate_fills_defaults_and_cleans():
    out = brokeraccounts.validate({"ibkr_account": " du123 ", "ibkr_port": "4002",
                                   "ibkr_client_id": "", "ibkr_host": "  ",
                                   "linked_traders": [LIVE_BOT, LIVE_BOT]},
                                  is_admin=False, env={})
    assert out["mode"] == "paper" and out["broker"] == "ibkr"
    assert out["ibkr_account"] == "DU123"
    assert out["ibkr_port"] == 4002 and out["ibkr_client_id"] is None and out["ibkr_host"] is None
    assert out["linked_traders"] == [LIVE_BOT]
    assert out["copy_enabled"] is False


@pytest.mark.parametrize("fields, message", [
    ({"broker": "alpaca"}, "Only IBKR"),
    ({"mode": "live"}, "Live trading needs"),
    ({"max_order_usd": 301}, r"at most \$300"),
    ({"daily_loss_limit_usd": 0}, r"above \$0"),
    ({"linked_traders": ["me"]}, "can't be linked"),
    ({"linked_traders": ["bot-BRK"]}, "can't be linked"),     # retired
    ({"ibkr_port": "abc"}, "whole number"),
    ({"ibkr_port": 70000}, "1–65535"),
    ({"ibkr_account": "DU-1"}, "letters and digits"),
])
def test_validate_rejects(fields, message):
    with pytest.raises(ValueError, match=message):
        brokeraccounts.validate(fields, is_admin=False, env={})


def test_live_needs_admin_and_server_switch():
    env = {"BROKER_ALLOW_LIVE": "1"}
    with pytest.raises(ValueError):
        brokeraccounts.validate({"mode": "live"}, is_admin=False, env=env)
    with pytest.raises(ValueError):
        brokeraccounts.validate({"mode": "live"}, is_admin=True, env={})
    assert brokeraccounts.validate({"mode": "live"}, is_admin=True, env=env)["mode"] == "live"


def test_server_caps_bound_the_account_limits():
    env = {"BROKER_MAX_ORDER_USD": "500"}
    assert brokeraccounts.validate({"max_order_usd": 450}, is_admin=False, env=env)["max_order_usd"] == 450
    with pytest.raises(ValueError):
        brokeraccounts.validate({"max_order_usd": 450}, is_admin=False, env={})


# ---- persistence -----------------------------------------------------------
def test_save_get_status_and_disconnect(owner):
    assert brokeraccounts.get(user_id=owner) is None
    saved = brokeraccounts.save({"ibkr_account": "du1", "linked_traders": [LIVE_BOT]},
                                user_id=owner, is_admin=False)
    assert saved["ibkr_account"] == "DU1" and saved["linked_traders"] == [LIVE_BOT]
    got = brokeraccounts.get(user_id=owner)
    assert got["check_requested_at"] is not None          # saving asks for a check
    assert [a["user_id"] for a in brokeraccounts.all_accounts()] == [owner]

    brokeraccounts.save_status(user_id=owner, connected=True, detail="ok",
                               account={"cash": 1.0}, positions=[{"symbol": "X"}],
                               checked_at=T0)
    st = brokeraccounts.status(user_id=owner)
    assert st["connected"] and st["checked_at"] == T0 and st["positions"] == [{"symbol": "X"}]
    brokeraccounts.save_status(user_id=owner, connected=False, detail="down", checked_at=T0)
    assert brokeraccounts.status(user_id=owner)["account"] is None

    brokeraccounts.disconnect(user_id=owner)
    assert brokeraccounts.get(user_id=owner) is None
    assert brokeraccounts.status(user_id=owner) is None


def test_accounts_are_per_user(owner):
    from stockanalyzer.auth import AuthService
    other = AuthService().create_user("other-user", "another long password here").id
    brokeraccounts.save({"ibkr_account": "DU1"}, user_id=owner, is_admin=False)
    brokeraccounts.save({"ibkr_account": "DU2"}, user_id=other, is_admin=False)
    assert brokeraccounts.get(user_id=owner)["ibkr_account"] == "DU1"
    assert brokeraccounts.get(user_id=other)["ibkr_account"] == "DU2"
    assert not brokeraccounts.request_check(user_id="nobody")


# ---- settings from a saved account ------------------------------------------
def test_broker_settings_fall_back_to_server_env():
    env = {"IBKR_HOST": "ib-gateway", "IBKR_PORT": "4004", "IBKR_CLIENT_ID": "21"}
    s = BrokerSettings.from_account({"broker": "ibkr", "mode": "paper"}, env)
    assert (s.broker, s.ibkr_host, s.ibkr_port, s.ibkr_client_id) == ("ibkr", "ib-gateway", 4004, 21)
    s = BrokerSettings.from_account({"broker": "ibkr", "mode": "paper", "ibkr_host": "10.0.0.5",
                                     "ibkr_port": 4002, "ibkr_client_id": 0,
                                     "ibkr_account": "DU9"}, env)
    assert (s.ibkr_host, s.ibkr_port, s.ibkr_client_id, s.ibkr_account) == ("10.0.0.5", 4002, 0, "DU9")
    assert BrokerSettings.from_account({"mode": "paper"}, {}).ibkr_port == 4002


def test_broker_settings_live_needs_server_switch():
    with pytest.raises(BrokerConfigError):
        BrokerSettings.from_account({"broker": "ibkr", "mode": "live"}, {})
    s = BrokerSettings.from_account({"broker": "ibkr", "mode": "live"}, {"BROKER_ALLOW_LIVE": "1"})
    assert s.mode == "live" and s.ibkr_port == 4001


def test_router_settings_need_both_switches_and_take_the_lower_limit():
    account = {"copy_enabled": True, "linked_traders": [LIVE_BOT],
               "max_order_usd": 200, "daily_loss_limit_usd": 50}
    assert not RouterSettings.from_account(account, {}).enabled
    r = RouterSettings.from_account(account, {"BROKER_TRADING_ENABLED": "1"})
    assert r.enabled and r.traders == frozenset({LIVE_BOT})
    assert r.max_order_usd == 200 and r.daily_loss_limit_usd == 30      # server cap 30 wins
    assert not RouterSettings.from_account({**account, "copy_enabled": False},
                                           {"BROKER_TRADING_ENABLED": "1"}).enabled


# ---- poller ------------------------------------------------------------------
class _Down:
    name, mode = "ibkr", "paper"

    def __init__(self):
        self.closed = False

    def health(self):
        return Health("ibkr", "paper", False, "IB Gateway at h:1 not reachable (ConnectionRefusedError).")

    def close(self):
        self.closed = True


class _BrokenReads(SimBroker):
    def positions(self):
        raise BrokerUnavailable("socket dropped")


def _poller(accounts, make, saved, clock=lambda: T0):
    return BrokerPoller(load_accounts=lambda: accounts, make_broker=make, clock=clock,
                        save_status=lambda **kw: saved.append(kw))


def _acct(uid="u1", **kw):
    return {"user_id": uid, "broker": "ibkr", "mode": "paper", **kw}


def test_snapshot_of_a_connected_broker():
    snap = snapshot(SimBroker())
    assert snap["connected"] and snap["account"]["cash"] == 1000.0
    assert snap["positions"] == [] and snap["open_orders"] == []


def test_snapshot_reports_a_failed_read():
    snap = snapshot(_BrokenReads())
    assert not snap["connected"] and "socket dropped" in snap["detail"]


def test_poller_checks_saves_and_reuses_the_connection():
    saved, made = [], []

    def make(settings):
        made.append(settings)
        return SimBroker()

    p = _poller([_acct()], make, saved)
    assert p.poll_due() == 1
    assert saved[0]["user_id"] == "u1" and saved[0]["connected"] and saved[0]["checked_at"] == T0
    assert p.poll_due() == 0                              # not due again yet
    p.poll_one(_acct())
    assert len(made) == 1                                 # same settings → same connector


def test_poller_is_due_on_interval_and_on_request():
    now = {"t": T0}
    saved = []
    accounts = [_acct()]
    p = _poller(accounts, lambda s: SimBroker(), saved, clock=lambda: now["t"])
    p.poll_due()
    now["t"] = T0 + timedelta(seconds=10)
    assert p.poll_due() == 0
    accounts[0]["check_requested_at"] = T0 + timedelta(seconds=5)
    assert p.poll_due() == 1                              # "Check now"
    now["t"] = T0 + timedelta(seconds=80)
    assert p.poll_due() == 1                              # 60 s interval


def test_poller_records_down_and_errors_without_raising():
    saved = []
    p = _poller([_acct("a"), _acct("b")],
                lambda s: _Down() if s.ibkr_client_id == 1 else (_ for _ in ()).throw(RuntimeError("boom")),
                saved)
    p.load_accounts = lambda: [_acct("a", ibkr_client_id=1), _acct("b", ibkr_client_id=2)]
    assert p.poll_due() == 2
    by = {s["user_id"]: s for s in saved}
    assert not by["a"]["connected"] and "not reachable" in by["a"]["detail"]
    assert not by["b"]["connected"] and by["b"]["detail"] == "boom"


def test_poller_records_a_bad_config():
    saved = []
    p = _poller([_acct(mode="live")], lambda s: SimBroker(), saved)
    p.poll_due()
    assert not saved[0]["connected"] and "BROKER_ALLOW_LIVE" in saved[0]["detail"]


def test_poller_closes_removed_and_changed_accounts():
    saved, made = [], []

    def make(settings):
        made.append(_Down())
        return made[-1]

    accounts = [_acct(ibkr_port=4002)]
    p = _poller(accounts, make, saved)
    p.poll_due()
    p.poll_one(_acct(ibkr_port=4004))                    # settings changed
    assert made[0].closed and not made[1].closed
    accounts.clear()
    p.poll_due()                                          # account removed on the page
    assert made[1].closed


def test_poller_survives_a_failing_account_list_and_status_write():
    p = BrokerPoller(load_accounts=lambda: (_ for _ in ()).throw(RuntimeError("db down")),
                     save_status=lambda **kw: None)
    assert p.poll_due() == 0
    p = BrokerPoller(load_accounts=lambda: [_acct()], make_broker=lambda s: SimBroker(),
                     save_status=lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")))
    assert p.poll_due() == 1


def test_poller_thread_runs_and_stops():
    saved = []
    polled = threading.Event()

    def save(**kw):
        saved.append(kw)
        polled.set()

    p = BrokerPoller(load_accounts=lambda: [_acct()], make_broker=lambda s: SimBroker(),
                     save_status=save)
    stop = threading.Event()
    with poller_thread(stop, p, tick_s=0.01) as thread:
        assert polled.wait(5)
    assert not thread.is_alive() and saved


# ---- page helpers -------------------------------------------------------------
def test_status_summary_states():
    assert page.status_summary(None, None, T0)["state"] == "none"
    acct = {"check_requested_at": T0}
    assert page.status_summary(acct, None, T0)["state"] == "waiting"
    up = {"checked_at": T0, "connected": True, "detail": "h:4002 | DU1", "account": None,
          "positions": [], "open_orders": []}
    s = page.status_summary(acct, up, T0 + timedelta(seconds=12))
    assert s["state"] == "connected" and "12 s ago" in s["headline"]
    down = {**up, "connected": False, "detail": "IB Gateway at h:1 not reachable (X)."}
    s = page.status_summary({"check_requested_at": T0 + timedelta(seconds=1)}, down,
                            T0 + timedelta(seconds=400))
    assert s["state"] == "down"
    assert any("IBKR Mobile" in line for line in s["lines"])
    assert any("on its way" in line for line in s["lines"])
    assert any("may be stopped" in line for line in s["lines"])


def test_friendly_detail_and_account_lines():
    assert "pip install" in page.friendly_detail("the IBKR connector needs ib_async: pip …")
    assert page.friendly_detail("") == "No detail."
    assert page.account_lines(None) == []
    lines = dict(page.account_lines({"account": {"account_id": "DU1", "mode": "paper",
                                                 "cash": 1000, "settled_cash": None,
                                                 "buying_power": 1000, "equity": 1000.5}}))
    assert lines["Cash"] == "$1,000.00" and lines["Settled cash"] == "–"
    assert lines["Account"] == "DU1 (paper)"


def test_form_defaults():
    assert page.form_defaults(None)["mode"] == "paper"
    assert page.form_defaults({"mode": "live"})["mode"] == "live"
