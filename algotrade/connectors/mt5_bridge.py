"""``MT5Backend`` implemented on top of the EA bridge (recommended on macOS + Wine)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .base import MT5Backend, MT5NotConnected, TradingDisabled
from .bridge_protocol import Command
from .bridge_server import BridgeHub, BridgeServer
from .models import (
    AccountInfo, AccountMode, Bar, Deal, MarginMode, OrderRequest, OrderResult, PendingOrder,
    Position, SymbolSpec, TerminalInfo, Tick, Timeframe,
)
from .server_clock import ServerClock

MAX_BARS_PER_CALL = 5000


class BridgeBackend(MT5Backend):
    name = "bridge"

    def __init__(self, hub: BridgeHub, command_timeout_s: float = 20.0, clock_rule: str = "live",
                 server: BridgeServer | None = None):
        self.hub = hub
        self.server = server
        self.command_timeout_s = command_timeout_s
        self.clock = ServerClock(clock_rule)
        self._trading_enabled = False

    # ---------------------------------------------------------------- lifecycle
    @classmethod
    def from_settings(cls, settings) -> "BridgeBackend":  # type: ignore[no-untyped-def]
        hub = BridgeHub(settings.bridge_heartbeat_timeout_s)
        server = BridgeServer(hub, settings.require_bridge_token(), settings.bridge_host,
                              settings.bridge_port, settings.bridge_allow_non_loopback)
        return cls(hub, settings.bridge_command_timeout_s, settings.broker_clock, server)

    def connect(self) -> None:
        if self.server is not None and not self.server._thread.is_alive():
            self.server.start()
        if not self.hub.ea_alive():
            raise MT5NotConnected("bridge server is up but MT5BridgeEA has not polled yet")
        self.terminal_info()  # also refreshes the live clock offset

    def shutdown(self) -> None:
        if self.server is not None:
            self.server.stop()

    def is_alive(self) -> bool:
        return self.hub.ea_alive()

    def enable_trading(self, enabled: bool) -> None:
        """Called only by the execution engine after its own mode/account checks."""
        self._trading_enabled = enabled

    HISTORY_TIMEOUT_S = 90.0  # large CopyRates/CopyTicks windows can take a while on first sync

    def _call(self, ctype: str, _timeout: float | None = None, **params: Any) -> Any:
        return self.hub.call(Command(ctype, {k: v for k, v in params.items() if v is not None}),
                             _timeout or self.command_timeout_s)

    # ---------------------------------------------------------------- read-only
    def terminal_info(self) -> TerminalInfo:
        d = self._call("terminal_info")
        if d.get("server_offset_s") is not None:
            self.clock.live_offset_s = int(d["server_offset_s"])
        return TerminalInfo(connected=bool(d["connected"]), trade_allowed=bool(d["trade_allowed"]),
                            name=d.get("name", ""), company=d.get("company", ""), path=d.get("path", ""),
                            build=int(d.get("build", 0)),
                            ping_ms=(d["ping_us"] / 1000.0) if d.get("ping_us") is not None else None,
                            server_time_offset_s=d.get("server_offset_s"))

    def account_info(self) -> AccountInfo:
        d = self._call("account_info")
        return AccountInfo(
            login=int(d["login"]), name=d.get("name", ""), server=d["server"], company=d["company"],
            currency=d["currency"], leverage=int(d["leverage"]),
            trade_mode=AccountMode.from_mt5(d["trade_mode"]), margin_mode=MarginMode(int(d["margin_mode"])),
            balance=d["balance"], equity=d["equity"], profit=d["profit"], margin=d["margin"],
            margin_free=d["margin_free"], margin_level=d["margin_level"] if d.get("margin", 0) > 0 else None,
            trade_allowed=bool(d["trade_allowed"]), trade_expert=bool(d["trade_expert"]))

    def symbols(self) -> list[str]:
        return list(self._call("symbols")["symbols"])

    def symbol_info(self, symbol: str) -> SymbolSpec:
        d = self._call("symbol_info", symbol=symbol)
        for key in ("sessions_quote", "sessions_trade"):
            d[key] = {str(day): [tuple(s) for s in sess] for day, sess in (d.get(key) or {}).items()}
        return SymbolSpec(**d)

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return bool(self._call("symbol_select", symbol=symbol, enable=enable)["selected"])

    def tick(self, symbol: str) -> Tick:
        d = self._call("tick", symbol=symbol)
        return Tick(symbol=symbol, time=self.clock.to_utc(d["time_msc"] / 1000), time_msc=int(d["time_msc"]),
                    bid=d["bid"], ask=d["ask"], last=d.get("last", 0.0), volume=d.get("volume", 0.0))

    def _bars(self, rows: list[list[float]]) -> list[Bar]:
        return [Bar(time=self.clock.to_utc(r[0]), open=r[1], high=r[2], low=r[3], close=r[4],
                    tick_volume=int(r[5]), spread=int(r[6]), real_volume=int(r[7]), server_epoch=int(r[0]))
                for r in rows]

    def rates(self, symbol: str, timeframe: Timeframe, start_pos: int, count: int) -> list[Bar]:
        out: list[Bar] = []
        remaining, pos = count, start_pos
        while remaining > 0:
            n = min(remaining, MAX_BARS_PER_CALL)
            rows = self._call("rates", _timeout=self.HISTORY_TIMEOUT_S, symbol=symbol, tf=timeframe.value, start=pos, count=n)["rows"]
            out = self._bars(rows) + out  # older chunk goes first
            if len(rows) < n:
                break
            remaining -= n
            pos += n
        return out

    def rates_range(self, symbol: str, timeframe: Timeframe, date_from: datetime, date_to: datetime) -> list[Bar]:
        rows = self._call("rates_range", _timeout=self.HISTORY_TIMEOUT_S, symbol=symbol, tf=timeframe.value,
                          frm=self.clock.to_server_epoch(date_from), to=self.clock.to_server_epoch(date_to))["rows"]
        return self._bars(rows)

    def ticks_range(self, symbol: str, date_from: datetime, date_to: datetime) -> list[Tick]:
        frm = self.clock.to_server_epoch(date_from) * 1000
        to = self.clock.to_server_epoch(date_to) * 1000
        rows: list[list[float]] = []
        while True:  # the EA caps each reply; page forward until it says it is complete
            d = self._call("ticks_range", _timeout=self.HISTORY_TIMEOUT_S, symbol=symbol, frm=frm, to=to)
            rows.extend(d["rows"])
            if not d.get("truncated") or not d["rows"]:
                break
            frm = int(d["rows"][-1][0]) + 1
        return [Tick(symbol=symbol, time=self.clock.to_utc(r[0] / 1000), time_msc=int(r[0]), bid=r[1], ask=r[2],
                     last=r[3], volume=r[4]) for r in rows]

    def _ts(self, v: Any) -> datetime | None:
        return self.clock.to_utc(v) if v else None

    def positions(self, symbol: str | None = None) -> list[Position]:
        rows = self._call("positions", symbol=symbol)["rows"]
        return [Position(**{**r, "time": self._ts(r.get("time"))}) for r in rows]

    def orders(self, symbol: str | None = None) -> list[PendingOrder]:
        rows = self._call("orders", symbol=symbol)["rows"]
        return [PendingOrder(**{**r, "time_setup": self._ts(r.get("time_setup"))}) for r in rows]

    def history_deals(self, date_from: datetime, date_to: datetime) -> list[Deal]:
        rows = self._call("history_deals", frm=self.clock.to_server_epoch(date_from),
                          to=self.clock.to_server_epoch(date_to))["rows"]
        return [Deal(**{**r, "time": self._ts(r.get("time"))}) for r in rows]

    @staticmethod
    def _req_params(r: OrderRequest) -> dict[str, Any]:
        return {"action": r.action, "symbol": r.symbol, "volume": r.volume, "type": r.type, "price": r.price,
                "sl": r.sl, "tp": r.tp, "deviation": r.deviation, "magic": r.magic,
                "comment": r.comment[:31] if r.comment else None, "filling": r.type_filling,
                "type_time": r.type_time, "position": r.position or None, "order": r.order or None}

    def order_check(self, request: OrderRequest) -> OrderResult:
        d = self._call("order_check", **self._req_params(request))
        return OrderResult(retcode=int(d["retcode"]), comment=d.get("comment", ""), raw=d)

    def calc_profit(self, symbol: str, order_type: int, volume: float, price_open: float,
                    price_close: float) -> float:
        d = self._call("calc_profit", symbol=symbol, type=order_type, volume=volume, price_open=price_open,
                       price_close=price_close)
        return float(d["profit"])

    # ---------------------------------------------------------------- trading
    def order_send(self, request: OrderRequest) -> OrderResult:
        if not self._trading_enabled:
            raise TradingDisabled("order_send refused: trading not enabled by the execution engine")
        d = self._call("order_send", **self._req_params(request))
        return OrderResult(retcode=int(d["retcode"]), comment=d.get("comment", ""), order=int(d.get("order", 0)),
                           deal=int(d.get("deal", 0)), volume=float(d.get("volume", 0)),
                           price=float(d.get("price", 0)), request_id=int(d.get("request_id", 0)), raw=d)

