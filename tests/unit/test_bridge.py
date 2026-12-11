from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from algotrade.connectors.base import MT5Error, MT5NotConnected, TradingDisabled
from algotrade.connectors.bridge_protocol import Command, ProtocolError, encode_batch
from algotrade.connectors.bridge_server import BridgeHub, create_app
from algotrade.connectors.models import AccountMode, OrderRequest, Timeframe
from algotrade.connectors.mt5_bridge import BridgeBackend
from tests.fakes import LOOPBACK, TOKEN, FakeEA


@pytest.fixture()
def hub():
    return BridgeHub(heartbeat_timeout_s=5)


@pytest.fixture()
def app(hub):
    return create_app(hub, TOKEN)


@pytest.fixture()
def backend(hub):
    return BridgeBackend(hub, command_timeout_s=5, clock_rule="fixed:+120")


# ---------------------------------------------------------------- protocol
def test_command_roundtrip():
    c = Command("rates", {"symbol": "XAUUSD.a", "tf": "M15", "start": 0, "count": 500})
    d = Command.decode(c.encode())
    assert (d.id, d.type, d.params) == (c.id, "rates", {"symbol": "XAUUSD.a", "tf": "M15", "start": "0", "count": "500"})
    assert encode_batch([c, d]).count("\n") == 2


@pytest.mark.parametrize("value", ["EURUSD\nX\torder_send", "a&b=c", "x=y", "q\"", "a" * 65])
def test_command_rejects_injection(value):
    with pytest.raises(ProtocolError):
        Command("tick", {"symbol": value})


def test_unknown_command_rejected():
    with pytest.raises(ProtocolError):
        Command("delete_everything")


# ---------------------------------------------------------------- server security
def test_requires_token(app):
    c = TestClient(app, client=LOOPBACK)
    assert c.post("/bridge/v1/poll", content="{}").status_code == 401
    assert c.post("/bridge/v1/poll", content="{}", headers={"X-Bridge-Token": "x" * 40}).status_code == 401
    assert c.get("/bridge/v1/status", headers={"X-Bridge-Token": TOKEN}).status_code == 200


def test_rejects_non_loopback_peer(app):
    c = TestClient(app, client=("192.168.1.20", 5000))
    assert c.get("/bridge/v1/status", headers={"X-Bridge-Token": TOKEN}).status_code == 403


def test_no_docs_or_openapi_exposed(app):
    c = TestClient(app, client=LOOPBACK)
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_short_token_refused(hub):
    with pytest.raises(ValueError):
        create_app(hub, "short")


def test_protocol_version_mismatch(app):
    c = TestClient(app, client=LOOPBACK)
    r = c.post("/bridge/v1/poll", content=json.dumps({"protocol": 99}), headers={"X-Bridge-Token": TOKEN})
    assert r.status_code == 426


# ---------------------------------------------------------------- hub behaviour
def test_no_ea_means_not_connected(backend):
    with pytest.raises(MT5NotConnected):
        backend.account_info()


def test_command_timeout_cleans_up(hub):
    hub.heartbeat({})  # EA "alive" but never answers
    with pytest.raises(MT5NotConnected, match="timed out"):
        hub.call(Command("account_info"), timeout_s=0.2)
    assert hub.status()["queued"] == 0 and hub.status()["inflight"] == 0


# ---------------------------------------------------------------- end to end over HTTP with the fake EA
def test_account_and_terminal(app, backend):
    with FakeEA(app):
        t = backend.terminal_info()
        a = backend.account_info()
    assert t.connected and t.server_time_offset_s == 7200
    assert a.trade_mode is AccountMode.DEMO and a.is_demo and a.is_hedging
    assert a.currency == "USD" and a.margin_level == 20025.0


def test_symbol_info_from_broker(app, backend):
    with FakeEA(app):
        s = backend.symbol_info("GOLD")
    assert s.trade_contract_size == 100.0 and s.volume_step == 0.01 and s.supports_ioc and not s.supports_fok
    assert s.sessions_trade["1"] == [(3660, 86340)]


def test_rates_are_chunked_and_ordered(app, backend):
    with FakeEA(app) as ea:
        bars = backend.rates("GOLD", Timeframe.M15, 0, 12000)
    rate_calls = [c for c in ea.received if c.type == "rates"]
    assert [c.params["start"] for c in rate_calls] == ["0", "5000", "10000"]
    assert len(bars) == 12000
    assert all(b2.time > b1.time for b1, b2 in zip(bars, bars[1:]))
    # fixed +120 min clock: server epoch 1_765_000_800 -> UTC two hours earlier
    assert bars[-1].time.timestamp() == 1_765_000_800 - 7200


def test_rates_stop_when_history_ends(app, backend):
    with FakeEA(app, total_bars=700):
        bars = backend.rates("GOLD", Timeframe.M15, 0, 12000)
    assert len(bars) == 700


def test_ticks_page_until_complete(app, backend):
    from datetime import datetime, timezone
    pages = iter([
        {"truncated": True, "rows": [[1000, 1.1, 1.2, 0, 0, 6], [2000, 1.1, 1.2, 0, 0, 6]]},
        {"truncated": False, "rows": [[3000, 1.1, 1.3, 0, 0, 6]]},
    ])
    seen = []

    def handler(cmd):
        seen.append(int(cmd.params["frm"]))
        return next(pages)

    with FakeEA(app, handlers={"ticks_range": handler}):
        ticks = backend.ticks_range("GOLD", datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert [t.time_msc for t in ticks] == [1000, 2000, 3000]
    assert seen[1] == 2001


def test_ea_error_propagates(app, backend):
    def boom(cmd):
        raise RuntimeError("unknown symbol NOPE")
    with FakeEA(app, handlers={"symbol_info": boom}):
        with pytest.raises(MT5Error, match="unknown symbol NOPE"):
            backend.symbol_info("NOPE")


def test_order_send_refused_until_enabled(app, backend):
    req = OrderRequest(action=1, symbol="GOLD", volume=0.01, type=0, price=2400.2, sl=2390, tp=2420, magic=70000001)
    with FakeEA(app) as ea:
        with pytest.raises(TradingDisabled):
            backend.order_send(req)
        assert not any(c.type == "order_send" for c in ea.received)
        assert backend.order_check(req).retcode == 0


def test_calc_profit_is_a_read_command(app, backend):
    with FakeEA(app) as ea:
        assert backend.calc_profit("GOLD", 1, 1.0, 2400.2, 2405.2) == pytest.approx(-500.0)
        assert ea.received[-1].type == "calc_profit"
