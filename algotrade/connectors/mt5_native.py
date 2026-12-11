"""``MT5Backend`` on the official ``MetaTrader5`` Python package.

The package ships Windows wheels only and talks to terminal64.exe over Windows IPC, so on
macOS it works only from a *Windows* Python running inside the same Wine prefix as the
terminal (approach 2 in docs/platform/INTEGRATION_DECISION.md). Importing it from native
macOS Python fails, and this module reports that plainly instead of pretending.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .base import MT5Backend, MT5Error, MT5NotConnected, TradingDisabled
from .models import (
    AccountInfo, AccountMode, Bar, Deal, MarginMode, OrderRequest, OrderResult, PendingOrder,
    Position, SymbolSpec, TerminalInfo, Tick, Timeframe,
)
from .server_clock import ServerClock

_DAYS = range(7)


def _import_mt5() -> Any:
    try:
        import MetaTrader5 as mt5  # type: ignore[import-not-found]
    except ImportError as exc:
        raise MT5NotConnected(
            "MetaTrader5 package not importable. It only runs under Windows Python (e.g. inside your "
            "Wine prefix). On macOS use MT5_BACKEND=bridge.") from exc
    return mt5


class NativeBackend(MT5Backend):
    name = "native"

    def __init__(self, terminal_path: str | None = None, clock_rule: str = "live", mt5_module: Any = None):
        self.terminal_path = terminal_path
        self.clock = ServerClock(clock_rule)
        self._mt5 = mt5_module
        self._trading_enabled = False

    @property
    def mt5(self) -> Any:
        if self._mt5 is None:
            self._mt5 = _import_mt5()
        return self._mt5

    def _err(self, what: str) -> MT5Error:
        code, msg = self.mt5.last_error()
        return MT5Error(f"{what} failed: {msg}", code)

    def connect(self) -> None:
        kwargs = {"path": self.terminal_path} if self.terminal_path else {}
        if not self.mt5.initialize(**kwargs):
            code, msg = self.mt5.last_error()
            raise MT5NotConnected(f"mt5.initialize failed: {msg}", code)
        self.terminal_info()

    def login(self, login: int, password: str, server: str) -> None:
        if not self.mt5.login(login, password=password, server=server):
            raise self._err("mt5.login")

    def shutdown(self) -> None:
        if self._mt5 is not None:
            self._mt5.shutdown()

    def is_alive(self) -> bool:
        try:
            return self.mt5.terminal_info() is not None
        except MT5NotConnected:
            return False

    def enable_trading(self, enabled: bool) -> None:
        self._trading_enabled = enabled

    # ---------------------------------------------------------------- read-only
    def terminal_info(self) -> TerminalInfo:
        t = self.mt5.terminal_info()
        if t is None:
            raise MT5NotConnected("terminal_info() returned None")
        return TerminalInfo(connected=bool(t.connected), trade_allowed=bool(t.trade_allowed), name=t.name,
                            company=t.company, path=t.path, build=int(t.build), ping_ms=t.ping_last / 1000.0)

    def account_info(self) -> AccountInfo:
        a = self.mt5.account_info()
        if a is None:
            raise self._err("account_info")
        return AccountInfo(
            login=a.login, name=a.name, server=a.server, company=a.company, currency=a.currency,
            leverage=a.leverage, trade_mode=AccountMode.from_mt5(a.trade_mode), margin_mode=MarginMode(a.margin_mode),
            balance=a.balance, equity=a.equity, profit=a.profit, margin=a.margin, margin_free=a.margin_free,
            margin_level=a.margin_level if a.margin > 0 else None, trade_allowed=bool(a.trade_allowed),
            trade_expert=bool(a.trade_expert))

    def symbols(self) -> list[str]:
        syms = self.mt5.symbols_get()
        if syms is None:
            raise self._err("symbols_get")
        return [s.name for s in syms]

    def symbol_info(self, symbol: str) -> SymbolSpec:
        s = self.mt5.symbol_info(symbol)
        if s is None:
            raise self._err(f"symbol_info({symbol})")
        # Session times are not exposed by the Python package; use the bridge for them.
        return SymbolSpec(
            name=s.name, description=s.description, path=s.path, visible=s.visible, digits=s.digits, point=s.point,
            trade_tick_size=s.trade_tick_size, trade_tick_value=s.trade_tick_value,
            trade_tick_value_profit=s.trade_tick_value_profit, trade_tick_value_loss=s.trade_tick_value_loss,
            trade_contract_size=s.trade_contract_size, volume_min=s.volume_min, volume_max=s.volume_max,
            volume_step=s.volume_step, trade_stops_level=s.trade_stops_level,
            trade_freeze_level=s.trade_freeze_level, trade_mode=s.trade_mode, trade_exemode=s.trade_exemode,
            filling_mode=s.filling_mode, order_mode=s.order_mode, currency_base=s.currency_base,
            currency_profit=s.currency_profit, currency_margin=s.currency_margin, spread=s.spread,
            spread_float=s.spread_float, bid=s.bid, ask=s.ask, swap_mode=s.swap_mode, swap_long=s.swap_long,
            swap_short=s.swap_short, swap_rollover3days=s.swap_rollover3days)

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return bool(self.mt5.symbol_select(symbol, enable))

    def tick(self, symbol: str) -> Tick:
        t = self.mt5.symbol_info_tick(symbol)
        if t is None:
            raise self._err(f"symbol_info_tick({symbol})")
        return Tick(symbol=symbol, time=self.clock.to_utc(t.time_msc / 1000), time_msc=t.time_msc, bid=t.bid,
                    ask=t.ask, last=t.last, volume=t.volume)

    def _tf(self, tf: Timeframe) -> int:
        return getattr(self.mt5, f"TIMEFRAME_{tf.value}")

    def _bars(self, arr: Any) -> list[Bar]:
        if arr is None:
            raise self._err("copy_rates")
        return [Bar(time=self.clock.to_utc(int(r["time"])), open=float(r["open"]), high=float(r["high"]),
                    low=float(r["low"]), close=float(r["close"]), tick_volume=int(r["tick_volume"]),
                    spread=int(r["spread"]), real_volume=int(r["real_volume"]), server_epoch=int(r["time"]))
                for r in arr]

    def rates(self, symbol: str, timeframe: Timeframe, start_pos: int, count: int) -> list[Bar]:
        return self._bars(self.mt5.copy_rates_from_pos(symbol, self._tf(timeframe), start_pos, count))

    def _server_dt(self, utc: datetime) -> datetime:
        return datetime.utcfromtimestamp(self.clock.to_server_epoch(utc))

    def rates_range(self, symbol: str, timeframe: Timeframe, date_from: datetime, date_to: datetime) -> list[Bar]:
        return self._bars(self.mt5.copy_rates_range(symbol, self._tf(timeframe), self._server_dt(date_from),
                                                    self._server_dt(date_to)))

    def ticks_range(self, symbol: str, date_from: datetime, date_to: datetime) -> list[Tick]:
        arr = self.mt5.copy_ticks_range(symbol, self._server_dt(date_from), self._server_dt(date_to),
                                        self.mt5.COPY_TICKS_ALL)
        if arr is None:
            raise self._err("copy_ticks_range")
        return [Tick(symbol=symbol, time=self.clock.to_utc(int(r["time_msc"]) / 1000), time_msc=int(r["time_msc"]),
                     bid=float(r["bid"]), ask=float(r["ask"]), last=float(r["last"]), volume=float(r["volume"]))
                for r in arr]

    def positions(self, symbol: str | None = None) -> list[Position]:
        rows = self.mt5.positions_get(symbol=symbol) if symbol else self.mt5.positions_get()
        if rows is None:
            raise self._err("positions_get")
        return [Position(ticket=p.ticket, symbol=p.symbol, type=p.type, volume=p.volume, price_open=p.price_open,
                         sl=p.sl, tp=p.tp, price_current=p.price_current, profit=p.profit, swap=p.swap,
                         magic=p.magic, comment=p.comment, time=self.clock.to_utc(p.time),
                         identifier=p.identifier) for p in rows]

    def orders(self, symbol: str | None = None) -> list[PendingOrder]:
        rows = self.mt5.orders_get(symbol=symbol) if symbol else self.mt5.orders_get()
        if rows is None:
            raise self._err("orders_get")
        return [PendingOrder(ticket=o.ticket, symbol=o.symbol, type=o.type, volume_current=o.volume_current,
                             price_open=o.price_open, sl=o.sl, tp=o.tp, magic=o.magic, comment=o.comment,
                             time_setup=self.clock.to_utc(o.time_setup)) for o in rows]

    def history_deals(self, date_from: datetime, date_to: datetime) -> list[Deal]:
        rows = self.mt5.history_deals_get(self._server_dt(date_from), self._server_dt(date_to))
        if rows is None:
            raise self._err("history_deals_get")
        return [Deal(ticket=d.ticket, order=d.order, position_id=d.position_id, symbol=d.symbol, type=d.type,
                     entry=d.entry, volume=d.volume, price=d.price, profit=d.profit, commission=d.commission,
                     swap=d.swap, fee=d.fee, magic=d.magic, comment=d.comment, time=self.clock.to_utc(d.time))
                for d in rows]

    @staticmethod
    def _req(r: OrderRequest) -> dict[str, Any]:
        req = {"action": r.action, "symbol": r.symbol, "volume": r.volume, "type": r.type, "price": r.price,
               "sl": r.sl, "tp": r.tp, "deviation": r.deviation, "magic": r.magic, "comment": r.comment[:31],
               "type_filling": r.type_filling, "type_time": r.type_time}
        if r.position:
            req["position"] = r.position
        if r.order:
            req["order"] = r.order
        return req

    def order_check(self, request: OrderRequest) -> OrderResult:
        res = self.mt5.order_check(self._req(request))
        if res is None:
            raise self._err("order_check")
        return OrderResult(retcode=res.retcode, comment=res.comment, raw=res._asdict())

    def calc_profit(self, symbol: str, order_type: int, volume: float, price_open: float,
                    price_close: float) -> float:
        v = self.mt5.order_calc_profit(order_type, symbol, volume, price_open, price_close)
        if v is None:
            raise self._err("order_calc_profit")
        return float(v)

    def order_send(self, request: OrderRequest) -> OrderResult:
        if not self._trading_enabled:
            raise TradingDisabled("order_send refused: trading not enabled by the execution engine")
        res = self.mt5.order_send(self._req(request))
        if res is None:
            raise self._err("order_send")
        return OrderResult(retcode=res.retcode, comment=res.comment, order=res.order, deal=res.deal,
                           volume=res.volume, price=res.price, request_id=res.request_id,
                           raw={k: v for k, v in res._asdict().items() if k != "request"})
