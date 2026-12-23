"""Broker interface: settings, the simulated broker, and the router."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import yaml

from stockanalyzer.brokers import (
    Broker, BracketRequest, BrokerConfigError, BrokerSettings, BrokerUnavailable, OrderRejected,
    OrderRequest, OrderState, RouterSettings, get_broker, leg_id, round_price,
)
from stockanalyzer.brokers.router import Router, entry_id, exit_id, plan_qty, realized_today
from stockanalyzer.brokers.sim import SimBroker

# 2026-11-24 (Tuesday) 10:30 ET, inside regular hours.
RTH = pd.Timestamp("2026-11-24 10:30", tz="America/New_York").timestamp()
PRE = pd.Timestamp("2026-11-24 08:00", tz="America/New_York").timestamp()


# ---- settings / registry ---------------------------------------------------
def test_default_settings_are_sim_paper():
    s = BrokerSettings.from_env({})
    assert (s.broker, s.mode, s.ibkr_port) == ("sim", "paper", 4002)


def test_live_needs_the_second_switch():
    with pytest.raises(BrokerConfigError):
        BrokerSettings.from_env({"BROKER": "ibkr", "BROKER_MODE": "live"})
    s = BrokerSettings.from_env({"BROKER": "ibkr", "BROKER_MODE": "live", "BROKER_ALLOW_LIVE": "1"})
    assert (s.mode, s.ibkr_port) == ("live", 4001)


def test_unknown_broker_is_a_config_error():
    with pytest.raises(BrokerConfigError):
        BrokerSettings.from_env({"BROKER": "robinhood"})


def test_switching_broker_is_one_setting():
    for name, cls in (("sim", "SimBroker"), ("ibkr", "IBKRBroker"), ("alpaca", "AlpacaBroker")):
        b = get_broker(BrokerSettings.from_env({"BROKER": name}))
        assert type(b).__name__ == cls and b.name == name
        assert isinstance(b, Broker)


def test_router_settings_default_off():
    r = RouterSettings.from_env({})
    assert not r.enabled and r.traders == frozenset() and r.max_order_usd == 300
    r = RouterSettings.from_env({"BROKER_TRADING_ENABLED": "1",
                                 "BROKER_MIRROR_TRADERS": "bot-gap-go, me"})
    assert r.enabled and r.traders == {"bot-gap-go", "me"}


def test_order_request_validation():
    with pytest.raises(ValueError):
        OrderRequest("x", "SNXX", "buy", 0)
    with pytest.raises(ValueError):
        OrderRequest("x", "SNXX", "buy", 1.5)
    with pytest.raises(ValueError):
        OrderRequest("x", "SNXX", "buy", 1, "limit")
    with pytest.raises(ValueError):
        BracketRequest("x", "SNXX", 1, stop_price=11, target_price=10)
    assert round_price(12.3449) == 12.34
    assert round_price(0.12344) == 0.1234


# ---- SimBroker ---------------------------------------------------------------
def test_sim_market_order_fills_and_is_idempotent():
    b = SimBroker(cash=1000)
    b.set_price("SNXX", 30)
    first = b.place(OrderRequest("a1", "snxx", "buy", 10))
    again = b.place(OrderRequest("a1", "SNXX", "buy", 10))
    assert first.state is OrderState.FILLED and again == first
    assert b.account().cash == 700 and [p.qty for p in b.positions()] == [10]


def test_sim_rejects_without_cash():
    b = SimBroker(cash=100)
    b.set_price("SNXX", 30)
    with pytest.raises(OrderRejected):
        b.place(OrderRequest("a1", "SNXX", "buy", 10))


def test_sim_bracket_stop_hit_cancels_target():
    b = SimBroker(cash=1000)
    b.set_price("SNXX", 30)
    entry, stop, target = b.place_bracket(BracketRequest("t1", "SNXX", 10, 29, 32))
    assert entry.state is OrderState.FILLED and stop.state is OrderState.PENDING
    b.set_price("SNXX", 28.9)
    assert b.get_order("t1-stop").state is OrderState.FILLED
    assert b.get_order("t1-target").state is OrderState.CANCELLED
    assert b.positions() == [] and b.account().cash == pytest.approx(990)


def test_sim_limit_entry_arms_legs_only_after_fill():
    b = SimBroker(cash=1000)
    b.set_price("SNXX", 31)
    b.place_bracket(BracketRequest("t1", "SNXX", 10, 29, 33, entry_type="limit", entry_limit=30))
    b.set_price("SNXX", 33.5)          # above the target, but no position yet: nothing fills
    assert [o.state for o in map(b.get_order, ("t1", "t1-stop", "t1-target"))] == \
        [OrderState.PENDING] * 3
    b.set_price("SNXX", 30)
    assert b.get_order("t1").state is OrderState.FILLED
    assert b.get_order("t1-stop").state is OrderState.PENDING


def test_sim_modify_stop_and_cancel():
    b = SimBroker(cash=1000)
    b.set_price("SNXX", 30)
    b.place_bracket(BracketRequest("t1", "SNXX", 10, 29, 32))
    assert b.modify_stop("t1-stop", 29.5).stop_price == 29.5
    b.cancel("t1-target")
    assert b.get_order("t1-target").state is OrderState.CANCELLED


# ---- router ------------------------------------------------------------------
def _trade(**kw):
    t = dict(id="abc123", ticker="SNXX", trader="bot-gap-go", status="open",
             entry=30.0, stop=29.0, target=32.0, stake=1000.0)
    t.update(kw)
    return t


def _router(broker=None, clock=RTH, **settings):
    s = RouterSettings(enabled=True, traders=frozenset({"bot-gap-go"}), **settings)
    b = broker or SimBroker(cash=1000, clock=lambda: clock)
    if not broker:
        b.set_price("SNXX", 30)
    return Router(b, s, clock=lambda: clock), b


def test_plan_qty_caps_at_max_order():
    assert plan_qty(1000, 30, 300) == 10
    assert plan_qty(100, 30, 300) == 3
    assert plan_qty(1000, 400, 300) == 0


def test_router_places_capped_bracket():
    r, b = _router()
    res = r.on_open(_trade())
    assert res.action == "placed"
    entry = b.get_order(entry_id("abc123"))
    assert entry.qty == 10 and entry.state is OrderState.FILLED
    assert b.get_order(leg_id(entry_id("abc123"), "stop")).stop_price == 29.0


def test_router_ignores_unmirrored_and_disabled():
    r, b = _router()
    assert r.on_open(_trade(trader="me")).action == "skipped"
    off = Router(b, RouterSettings(enabled=False, traders=frozenset({"bot-gap-go"})),
                 clock=lambda: RTH)
    assert off.on_open(_trade()).action == "skipped"
    assert b.open_orders() == []


def test_router_skips_outside_rth_and_pending():
    r, _ = _router(clock=PRE)
    assert "regular trading hours" in r.on_open(_trade()).reason
    r, _ = _router()
    assert r.on_open(_trade(status="pending")).action == "skipped"


def test_router_respects_cash_and_whole_shares():
    r, _ = _router(max_order_usd=20)
    assert "whole share" in r.on_open(_trade()).reason
    b = SimBroker(cash=100, clock=lambda: RTH)
    b.set_price("SNXX", 30)
    r, _ = _router(broker=b)
    assert "settled cash" in r.on_open(_trade()).reason


def test_router_skips_an_order_too_small_for_its_fee():
    # +4% pays the $5 fee well on the virtual $1,000 but not on a $300 order ($12 gross).
    r, b = _router()
    res = r.on_open(_trade(target=31.2))
    assert res.action == "skipped" and "not worth the fee" in res.reason
    assert b.open_orders() == []
    r, _ = _router(max_order_usd=600)
    assert r.on_open(_trade(target=31.2)).action == "placed"


def test_router_daily_loss_limit():
    r, b = _router(daily_loss_limit_usd=5)
    r.on_open(_trade(id="t1"))
    b.set_price("SNXX", 28.5)                     # stop at 29 → −$10 on 10 shares
    assert realized_today(b.fills(0)) == pytest.approx(-10)
    b.set_price("SNXX", 30)
    assert "daily loss limit" in r.on_open(_trade(id="t2")).reason


def test_router_close_sells_remaining_and_cancels_legs():
    r, b = _router()
    r.on_open(_trade())
    res = r.on_close(_trade())
    assert res.action == "closed" and "sold 10" in res.reason
    assert b.get_order(exit_id("abc123")).state is OrderState.FILLED
    assert b.open_orders() == [] and b.positions() == []
    assert r.on_close(_trade()).action == "closed"   # repeat is harmless


def test_router_close_after_stop_is_already_flat():
    r, b = _router()
    r.on_open(_trade())
    b.set_price("SNXX", 28)
    assert r.on_close(_trade()).reason == "already flat at the broker"


def test_router_moves_stop():
    r, b = _router()
    r.on_open(_trade())
    assert r.on_stop_moved(_trade(stop=29.6)).action == "modified"
    assert b.get_order(leg_id(entry_id("abc123"), "stop")).stop_price == 29.6


def test_router_never_raises_when_broker_is_down():
    class Down(SimBroker):
        def account(self):
            raise BrokerUnavailable("gateway waiting for 2FA")
    b = Down(cash=1000, clock=lambda: RTH)
    b.set_price("SNXX", 30)
    r, _ = _router(broker=b)
    res = r.on_open(_trade())
    assert res.action == "failed" and "2FA" in res.reason


# ---- deployment overlay --------------------------------------------------------
def test_broker_overlay_keeps_gateway_private():
    overlay = yaml.safe_load(Path("compose.broker.yaml").read_text())
    gw = overlay["services"]["ib-gateway"]
    assert "ports" not in gw
    assert overlay["networks"]["broker"]["internal"] is True
    assert "TWS_PASSWORD" not in gw["environment"]          # password only as a secret file
    worker = overlay["services"]["radar-worker"]["environment"]
    assert worker["BROKER_TRADING_ENABLED"] == "${BROKER_TRADING_ENABLED:-0}"
