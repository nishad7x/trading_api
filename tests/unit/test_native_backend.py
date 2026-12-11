"""NativeBackend against a stand-in MetaTrader5 module (test double; shapes match the real package)."""
from collections import namedtuple

import numpy as np
import pytest

from algotrade.connectors.base import MT5NotConnected, TradingDisabled
from algotrade.connectors.models import AccountMode, OrderRequest, Timeframe
from algotrade.connectors.mt5_native import NativeBackend

Acc = namedtuple("Acc", "login name server company currency leverage trade_mode margin_mode balance equity profit "
                        "margin margin_free margin_level trade_allowed trade_expert")
Term = namedtuple("Term", "connected trade_allowed name company path build ping_last")


class StubMT5:
    TIMEFRAME_M15 = 15
    COPY_TICKS_ALL = -1

    def __init__(self, ok=True):
        self.ok = ok

    def initialize(self, **kw):
        return self.ok

    def last_error(self):
        return (-10003, "IPC initialize failed")

    def terminal_info(self):
        return Term(True, True, "MT5", "Broker", "C:/", 4755, 9000)

    def account_info(self):
        return Acc(1, "x", "B-Real", "B", "EUR", 30, 2, 0, 1000.0, 1000.0, 0.0, 0.0, 1000.0, 0.0, True, True)

    def copy_rates_from_pos(self, sym, tf, start, count):
        dt = [("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
              ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")]
        return np.array([(0, 1, 2, 0.5, 1.5, 10, 3, 0), (900, 1.5, 2, 1, 1.8, 12, 3, 0)], dtype=dt)


def test_initialize_failure_is_reported():
    with pytest.raises(MT5NotConnected, match="IPC"):
        NativeBackend(mt5_module=StubMT5(ok=False)).connect()


def test_conversions():
    b = NativeBackend(clock_rule="fixed:0", mt5_module=StubMT5())
    b.connect()
    a = b.account_info()
    assert a.trade_mode is AccountMode.REAL and not a.is_hedging and a.margin_level is None
    bars = b.rates("X", Timeframe.M15, 0, 2)
    assert [x.close for x in bars] == [1.5, 1.8] and bars[1].tick_volume == 12


def test_order_send_gated():
    with pytest.raises(TradingDisabled):
        NativeBackend(mt5_module=StubMT5()).order_send(OrderRequest(action=1, symbol="X"))


def test_import_error_on_macos_python():
    import importlib.util
    if importlib.util.find_spec("MetaTrader5") is not None:
        pytest.skip("MetaTrader5 installed here")
    with pytest.raises(MT5NotConnected, match="Windows Python"):
        NativeBackend().connect()
