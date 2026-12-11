"""TEST DOUBLES ONLY.

``FakeEA`` speaks the real bridge wire protocol over HTTP (through FastAPI's TestClient) so
the Python side can be tested end to end without a terminal. Its numbers are invented
fixtures for unit tests and must never be presented as broker data or as a successful MT5
connection. Live verification is ``python -m algotrade.cli check`` against a real terminal.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

from fastapi.testclient import TestClient

from algotrade.connectors.bridge_protocol import Command

TOKEN = "t" * 40
LOOPBACK = ("127.0.0.1", 50000)

ACCOUNT = {"login": 5550001, "name": "Test Holder", "server": "FakeBroker-Demo", "company": "FakeBroker Ltd",
           "currency": "USD", "leverage": 100, "trade_mode": 0, "margin_mode": 2, "balance": 10000.0,
           "equity": 10012.5, "profit": 12.5, "margin": 50.0, "margin_free": 9962.5, "margin_level": 20025.0,
           "trade_allowed": True, "trade_expert": True}
SYMBOLS = ["EURUSDm", "GOLD", "XAUUSD.a", "USTEC", "US30", "BTCUSD"]
SPEC = {"name": "GOLD", "description": "Gold vs USD", "path": "Metals\\GOLD", "visible": True, "digits": 2,
        "point": 0.01, "trade_tick_size": 0.01, "trade_tick_value": 1.0, "trade_tick_value_profit": 1.0,
        "trade_tick_value_loss": 1.0, "trade_contract_size": 100.0, "volume_min": 0.01, "volume_max": 50.0,
        "volume_step": 0.01, "trade_stops_level": 10, "trade_freeze_level": 0, "trade_mode": 4, "trade_exemode": 2,
        "filling_mode": 2, "order_mode": 127, "currency_base": "XAU", "currency_profit": "USD",
        "currency_margin": "XAU", "spread": 20, "spread_float": True, "bid": 2400.0, "ask": 2400.2,
        "sessions_quote": {"1": [[3600, 86400]]}, "sessions_trade": {"1": [[3660, 86340]]}}


class FakeEA:
    """Polls the bridge like MT5BridgeEA.mq5 would and answers with fixture data."""

    def __init__(self, app, token: str = TOKEN, total_bars: int = 12000, handlers: dict[str, Callable] | None = None,
                 server_offset_s: int = 7200):
        self.client = TestClient(app, client=LOOPBACK)
        self.headers = {"X-Bridge-Token": token}
        self.total_bars = total_bars
        self.server_offset_s = server_offset_s
        self.handlers = handlers or {}
        self.received: list[Command] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)

    # ---- fixture data
    def _bars(self, start: int, count: int) -> list[list[float]]:
        # bar index 0 = newest (forming); server-epoch timestamps 15 min apart
        newest = 1_765_000_800
        idx = range(min(self.total_bars, start + count) - 1, start - 1, -1)  # oldest -> newest
        return [[newest - i * 900, 2400.0, 2401.0, 2399.0, 2400.5, 100 + i, 20, 0] for i in idx]

    def answer(self, cmd: Command) -> dict[str, Any]:
        if cmd.type in self.handlers:
            return self.handlers[cmd.type](cmd)
        p = cmd.params
        if cmd.type == "terminal_info":
            return {"connected": True, "trade_allowed": True, "name": "MetaTrader 5", "company": "FakeBroker",
                    "path": "C:\\MT5", "build": 4755, "ping_us": 12000, "server_offset_s": self.server_offset_s}
        if cmd.type == "account_info":
            return ACCOUNT
        if cmd.type == "symbols":
            return {"symbols": SYMBOLS}
        if cmd.type == "symbol_info":
            return {**SPEC, "name": p["symbol"]}
        if cmd.type == "symbol_select":
            return {"selected": True}
        if cmd.type == "tick":
            return {"time_msc": int((time.time() + self.server_offset_s) * 1000), "bid": 2400.0, "ask": 2400.2,
                    "last": 0.0, "volume": 0.0}
        if cmd.type == "rates":
            return {"rows": self._bars(int(p["start"]), int(p["count"]))}
        if cmd.type in ("positions", "orders"):
            return {"rows": []}
        if cmd.type == "order_check":
            return {"retcode": 0, "comment": "Done", "margin": 48.0}
        if cmd.type == "calc_profit":  # 100 oz contract
            d = 1 if int(p.get("type", 0)) == 0 else -1
            return {"profit": (float(p["price_close"]) - float(p["price_open"])) * d * float(p["volume"]) * 100}
        if cmd.type == "order_send":
            return {"retcode": 10009, "comment": "Request executed", "order": 1, "deal": 2, "volume": 0.01,
                    "price": 2400.2, "request_id": 3}
        raise KeyError(cmd.type)

    # ---- polling loop
    def poll_once(self) -> None:
        hb = {"protocol": 1, "ea_version": "fake", "terminal_connected": True, "allow_trading": False,
              "allow_real": False, "server_offset_s": self.server_offset_s}
        r = self.client.post("/bridge/v1/poll", content=json.dumps(hb) + "\x00", headers=self.headers)
        r.raise_for_status()
        for line in filter(None, r.text.split("\n")):
            cmd = Command.decode(line)
            self.received.append(cmd)
            try:
                body = {"id": cmd.id, "ok": True, "data": self.answer(cmd)}
            except Exception as exc:  # noqa: BLE001 - mirrors EA error path
                body = {"id": cmd.id, "ok": False, "error": str(exc)}
            self.client.post("/bridge/v1/result", content=json.dumps(body), headers=self.headers).raise_for_status()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            time.sleep(0.005)

    def __enter__(self) -> "FakeEA":
        self.poll_once()
        self._t.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._t.join(timeout=2)
