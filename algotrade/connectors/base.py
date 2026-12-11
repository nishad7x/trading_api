"""Backend-agnostic MT5 interface.

Every method returns real data from a real terminal or raises. There is no "offline"
or "simulated" mode in this interface on purpose: a missing terminal must surface as
``MT5NotConnected``, never as fabricated data.
"""
from __future__ import annotations

import abc
from datetime import datetime, timezone

from .models import (
    AccountInfo, Bar, Deal, OrderRequest, OrderResult, PendingOrder, Position,
    SymbolSpec, TerminalInfo, Tick, Timeframe,
)


class MT5Error(RuntimeError):
    """Terminal or broker returned an error."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message if code is None else f"{message} (code {code})")
        self.code = code


class MT5NotConnected(MT5Error):
    """No terminal/bridge is reachable. Never swallow this into fake data."""


class TradingDisabled(MT5Error):
    """Order submission refused by a local safety gate (mode, account type, config)."""


class MT5Backend(abc.ABC):
    """Minimal surface the rest of the platform needs from MetaTrader 5."""

    name: str = "abstract"

    # ---- lifecycle
    @abc.abstractmethod
    def connect(self) -> None:
        """Attach to an already running terminal. Raise MT5NotConnected on failure."""

    def login(self, login: int, password: str, server: str) -> None:  # pragma: no cover - optional
        """Log the terminal into an account. Credentials must come from env/keychain."""
        raise MT5Error(f"{self.name} backend cannot log in programmatically; log in inside the terminal")

    @abc.abstractmethod
    def shutdown(self) -> None: ...

    @abc.abstractmethod
    def is_alive(self) -> bool:
        """Cheap liveness probe (bridge heartbeat fresh / native terminal_info not None)."""

    # ---- read-only
    @abc.abstractmethod
    def terminal_info(self) -> TerminalInfo: ...

    @abc.abstractmethod
    def account_info(self) -> AccountInfo: ...

    @abc.abstractmethod
    def symbols(self) -> list[str]:
        """Every symbol name the broker offers (not only Market Watch)."""

    @abc.abstractmethod
    def symbol_info(self, symbol: str) -> SymbolSpec: ...

    @abc.abstractmethod
    def symbol_select(self, symbol: str, enable: bool = True) -> bool: ...

    @abc.abstractmethod
    def tick(self, symbol: str) -> Tick: ...

    @abc.abstractmethod
    def rates(self, symbol: str, timeframe: Timeframe, start_pos: int, count: int) -> list[Bar]:
        """Bars ordered oldest->newest. start_pos=0 includes the currently forming bar."""

    @abc.abstractmethod
    def rates_range(self, symbol: str, timeframe: Timeframe, date_from: datetime,
                    date_to: datetime) -> list[Bar]: ...

    @abc.abstractmethod
    def ticks_range(self, symbol: str, date_from: datetime, date_to: datetime) -> list[Tick]: ...

    @abc.abstractmethod
    def positions(self, symbol: str | None = None) -> list[Position]: ...

    @abc.abstractmethod
    def orders(self, symbol: str | None = None) -> list[PendingOrder]: ...

    @abc.abstractmethod
    def history_deals(self, date_from: datetime, date_to: datetime) -> list[Deal]: ...

    @abc.abstractmethod
    def order_check(self, request: OrderRequest) -> OrderResult:
        """Broker-side validation without execution (margin, stops, volume)."""

    def calc_profit(self, symbol: str, order_type: int, volume: float, price_open: float,
                    price_close: float) -> float:
        """Broker-computed P&L (account currency) of a hypothetical position. Read-only (OrderCalcProfit)."""
        raise NotImplementedError

    # ---- trading (guarded)
    @abc.abstractmethod
    def order_send(self, request: OrderRequest) -> OrderResult:
        """Submit an order. Implementations must refuse unless trading was explicitly enabled."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
