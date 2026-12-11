"""MT5 connectivity: a backend-agnostic interface plus two real backends.

* ``bridge``  - MQL5 Expert Advisor (``mql5/MT5BridgeEA.mq5``) polling an authenticated
  localhost FastAPI server. Recommended for macOS + Wine.
* ``native``  - the official ``MetaTrader5`` package. Only works from Windows Python
  (e.g. Windows Python installed inside the same Wine prefix as the terminal).
"""
from .models import (
    AccountInfo, AccountMode, Bar, ConnectionState, OrderRequest, OrderResult,
    PendingOrder, Position, SymbolSpec, TerminalInfo, Tick, Timeframe,
)
from .base import MT5Backend, MT5Error, MT5NotConnected

__all__ = [
    "AccountInfo", "AccountMode", "Bar", "ConnectionState", "OrderRequest", "OrderResult",
    "PendingOrder", "Position", "SymbolSpec", "TerminalInfo", "Tick", "Timeframe",
    "MT5Backend", "MT5Error", "MT5NotConnected",
]
