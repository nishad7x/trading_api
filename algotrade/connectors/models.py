"""Typed data models shared by every MT5 backend.

Field names follow the MetaTrader5 Python API where one exists, so that the native and
bridge backends return identical objects. Nothing here holds credentials.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum, IntEnum
from typing import Any, Optional

from pydantic import BaseModel, Field


class Timeframe(str, Enum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"

    @property
    def minutes(self) -> int:
        return {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}[self.value]


class AccountMode(str, Enum):
    """MT5 ACCOUNT_TRADE_MODE: 0 demo, 1 contest, 2 real."""
    DEMO = "demo"
    CONTEST = "contest"
    REAL = "real"

    @classmethod
    def from_mt5(cls, value: int) -> "AccountMode":
        return {0: cls.DEMO, 1: cls.CONTEST, 2: cls.REAL}.get(int(value), cls.REAL)


class MarginMode(IntEnum):
    """MT5 ACCOUNT_MARGIN_MODE."""
    RETAIL_NETTING = 0
    EXCHANGE = 1
    RETAIL_HEDGING = 2


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"          # backend reachable AND terminal connected to broker
    TERMINAL_OFFLINE = "terminal_offline"  # backend reachable, terminal not connected to broker
    FAILED = "failed"                # retries exhausted


class TerminalInfo(BaseModel):
    connected: bool = Field(description="Terminal is connected to the broker trade server")
    trade_allowed: bool = Field(description="'Algo Trading' button enabled in the terminal")
    name: str = ""
    company: str = ""
    path: str = ""
    build: int = 0
    ping_ms: Optional[float] = None
    server_time_offset_s: Optional[int] = Field(
        default=None, description="Broker server time minus UTC, seconds (from EA TimeTradeServer-TimeGMT)")


class AccountInfo(BaseModel):
    login: int
    name: str = ""
    server: str
    company: str = Field(description="Broker name")
    currency: str
    leverage: int
    trade_mode: AccountMode
    margin_mode: MarginMode = MarginMode.RETAIL_HEDGING
    balance: float
    equity: float
    profit: float = Field(description="Floating P&L")
    margin: float = Field(description="Used margin")
    margin_free: float
    margin_level: Optional[float] = Field(default=None, description="Percent; None when no margin used")
    trade_allowed: bool = Field(description="Account allows trading")
    trade_expert: bool = Field(description="Account allows Expert Advisor trading")

    @property
    def is_demo(self) -> bool:
        return self.trade_mode == AccountMode.DEMO

    @property
    def is_hedging(self) -> bool:
        return self.margin_mode == MarginMode.RETAIL_HEDGING


class SymbolSpec(BaseModel):
    """Instrument specification exactly as reported by the broker. Never hardcode these."""
    name: str
    description: str = ""
    path: str = ""
    visible: bool = True
    digits: int
    point: float
    trade_tick_size: float
    trade_tick_value: float
    trade_tick_value_profit: Optional[float] = None
    trade_tick_value_loss: Optional[float] = None
    trade_contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    trade_stops_level: int = Field(description="Minimum stop distance, points")
    trade_freeze_level: int = Field(description="Freeze distance, points")
    trade_mode: int = Field(description="SYMBOL_TRADE_MODE: 0 disabled ... 4 full")
    trade_exemode: int = Field(description="SYMBOL_TRADE_EXEMODE")
    filling_mode: int = Field(description="Bit flags: 1 FOK, 2 IOC (BOC=4 on exchange)")
    order_mode: int = Field(default=0, description="Bit flags of allowed order types")
    currency_base: str = ""
    currency_profit: str = ""
    currency_margin: str = ""
    spread: int = Field(default=0, description="Current spread, points")
    spread_float: bool = True
    swap_mode: int = 0  # ENUM_SYMBOL_SWAP_MODE: 0 disabled, 1 points, 2 base ccy, 3 margin ccy, 4 deposit ccy, ...
    swap_long: float = 0.0
    swap_short: float = 0.0
    swap_rollover3days: int = 3  # weekday (0=Sunday) when triple swap is charged

    def swap_per_lot_per_night(self) -> tuple[Optional[float], Optional[float]]:
        """(long, short) swap in deposit currency per lot per night, where the mode allows exact conversion.

        Returned as COSTS (positive = you pay). None if the mode needs data we do not have.
        """
        if self.swap_mode == 0:
            return 0.0, 0.0
        if self.swap_mode == 1:  # points
            per_point = self.trade_tick_value / self.trade_tick_size * self.point
            return -self.swap_long * per_point, -self.swap_short * per_point
        if self.swap_mode == 4:  # deposit currency
            return -self.swap_long, -self.swap_short
        return None, None
    bid: Optional[float] = None
    ask: Optional[float] = None
    # day-of-week ("0"=Sunday) -> [(from_s, to_s)] seconds after midnight, broker server time
    sessions_quote: dict[str, list[tuple[int, int]]] = Field(default_factory=dict)
    sessions_trade: dict[str, list[tuple[int, int]]] = Field(default_factory=dict)

    @property
    def trading_enabled(self) -> bool:
        return self.trade_mode == 4  # SYMBOL_TRADE_MODE_FULL

    @property
    def supports_fok(self) -> bool:
        return bool(self.filling_mode & 1)

    @property
    def supports_ioc(self) -> bool:
        return bool(self.filling_mode & 2)


class Tick(BaseModel):
    symbol: str
    time: datetime = Field(description="UTC")
    time_msc: int = Field(description="Broker server time in ms (raw)")
    bid: float
    ask: float
    last: float = 0.0
    volume: float = 0.0

    @property
    def spread(self) -> float:
        return self.ask - self.bid


class Bar(BaseModel):
    """One OHLC bar. tick_volume is the number of price changes, NOT traded volume."""
    time: datetime = Field(description="Bar open time, UTC")
    open: float
    high: float
    low: float
    close: float
    tick_volume: int
    spread: int = Field(description="Spread in points as recorded by the broker for the bar")
    real_volume: int = Field(default=0, description="Exchange volume; 0 for most CFD/FX symbols")
    server_epoch: int = Field(default=0, description="Raw MT5 bar time: broker server wall clock encoded as epoch")


class Position(BaseModel):
    ticket: int
    symbol: str
    type: int = Field(description="0 buy, 1 sell")
    volume: float
    price_open: float
    sl: float
    tp: float
    price_current: float
    profit: float
    swap: float = 0.0
    magic: int = 0
    comment: str = ""
    time: Optional[datetime] = None
    identifier: int = 0


class PendingOrder(BaseModel):
    ticket: int
    symbol: str
    type: int
    volume_current: float
    price_open: float
    sl: float
    tp: float
    magic: int = 0
    comment: str = ""
    time_setup: Optional[datetime] = None


class Deal(BaseModel):
    ticket: int
    order: int
    position_id: int
    symbol: str
    type: int
    entry: int
    volume: float
    price: float
    profit: float
    commission: float = 0.0
    swap: float = 0.0
    fee: float = 0.0
    magic: int = 0
    comment: str = ""
    time: Optional[datetime] = None


class OrderRequest(BaseModel):
    """Mirror of MqlTradeRequest. Built only by the execution engine after risk approval."""
    action: int  # TRADE_ACTION_*
    symbol: str
    volume: float = 0.0
    type: int = 0
    price: float = 0.0
    sl: float = 0.0
    tp: float = 0.0
    deviation: int = 20
    magic: int = 0
    comment: str = ""
    type_filling: int = 0
    type_time: int = 0
    position: int = 0
    order: int = 0
    client_order_id: str = Field(default="", description="Idempotency key, sent in comment suffix")


class OrderResult(BaseModel):
    retcode: int
    comment: str = ""
    order: int = 0
    deal: int = 0
    volume: float = 0.0
    price: float = 0.0
    request_id: int = 0
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def ok(self) -> bool:
        # 10009 DONE, 10008 PLACED, 10010 DONE_PARTIAL
        return self.retcode in (10008, 10009, 10010)
