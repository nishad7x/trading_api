"""Shadow runner: never sends, fills paper trades with the backtester's rules, survives restarts."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from algotrade.config import Settings
from algotrade.connectors.models import Bar
from algotrade.live import PaperBook, ShadowRunner, WatchItem, load_watchlist
from algotrade.live.shadow import PaperPosition, shadow_report
from tests.unit.test_risk import StubBackend, spec


class BarsBackend(StubBackend):
    """StubBackend plus a bar feed; ``self.n`` completed bars are visible (+1 forming)."""

    def __init__(self, closes, **kw):
        super().__init__(calc=100, **kw)
        t = pd.date_range("2026-12-14 00:00", periods=len(closes), freq="15min", tz="UTC")
        self.rows = [Bar(time=ti.to_pydatetime(), open=c - 0.1, high=c + 0.5, low=c - 0.5, close=c, tick_volume=100,
                         spread=20) for ti, c in zip(t, closes)]
        self.n = 50

    def rates(self, symbol, tf, start_pos, count):
        vis = self.rows[: self.n + 1]
        return vis[-count:]


def runner(tmp_path, backend, items, mode="demo"):
    s = Settings(ALGOTRADE_MODE=mode, ALGOTRADE_SYMBOLS="XAUUSD,NAS100")
    now = lambda: datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)  # noqa: E731
    return ShadowRunner(backend, s, items, log_dir=str(tmp_path / "logs"), state_dir=str(tmp_path / "state"),
                        limits_path=str(tmp_path / "none.yaml"), lookback=200, clock=now)


def test_repo_watchlist_loads():
    wl = load_watchlist("config/watchlist.yaml")
    assert {w.strategy for w in wl} >= {"donchian_breakout"} and all(w.symbol in ("XAUUSD", "NAS100") for w in wl)


def test_shadow_never_sends_even_when_settings_say_demo(tmp_path):
    closes = np.r_[np.full(40, 2400.0), np.linspace(2400, 2440, 40), np.full(60, 2440.0)]
    b = BarsBackend(closes)
    r = runner(tmp_path, b, [WatchItem("XAUUSD", "donchian_breakout", {"period": 20})], mode="demo")
    seen = []
    for n in range(30, len(closes) - 1):
        b.n = n
        seen += r.step()
    assert b.sent == [] and b.checked == []
    sigs = [e for e in seen if e.get("event") == "signal"]
    assert sigs and all(e["status"] in ("shadow", "rejected") for e in sigs)
    assert any(e.get("paper_open") for e in sigs)
    assert all(e.get("grade") in ("A*", "A", "B", "C") and "grade" in e["explanation"] for e in sigs)


def test_each_bar_is_evaluated_once(tmp_path):
    b = BarsBackend(np.r_[np.full(40, 2400.0), np.linspace(2400, 2440, 60)])
    r = runner(tmp_path, b, [WatchItem("XAUUSD", "donchian_breakout", {"period": 20})])
    b.n = 60
    first = r.step()
    assert r.step() == [] or all(e.get("event") == "paper_close" for e in r.step())
    assert len([e for e in first if e.get("event") == "signal"]) <= 1


def _bar(t, o, h, lo, c, spread=0):
    return {"time": pd.Timestamp(t, tz="UTC"), "open": o, "high": h, "low": lo, "close": c, "spread": spread}


def test_paper_fill_next_open_and_stop_first(tmp_path):
    book = PaperBook(str(tmp_path / "p.json"))
    p = PaperPosition("k", "XAUUSD", "s", 1, "2026-12-14 09:00:00+00:00", 0.1, sl=2395.0, tp=2410.0,
                      loss_per_lot_at_stop=500.0)
    bars = pd.DataFrame([_bar("2026-12-14 09:00", 2400, 2401, 2399, 2400),
                         _bar("2026-12-14 09:15", 2400.0, 2402, 2399, 2401, spread=20),   # entry 2400 + 0.20
                         _bar("2026-12-14 09:30", 2401, 2411, 2394, 2405)])               # SL and TP same bar
    out = book.update(p, bars, point=0.01)
    assert p.entry == pytest.approx(2400.2) and out["exit_reason"] == "stop" and out["exit"] == 2395.0
    # $500 per lot over a 5.20 stop distance -> $96.15 per 1.00 per lot; loss 5.20 x 96.15 x 0.1 = -50
    assert out["net"] == pytest.approx(-50.0, abs=0.01) and out["r_multiple"] == pytest.approx(-1.0)


def test_short_paper_trade_hits_target_at_ask(tmp_path):
    book = PaperBook(str(tmp_path / "p.json"))
    p = PaperPosition("k", "XAUUSD", "s", -1, "2026-12-14 09:00:00+00:00", 0.1, sl=2405.0, tp=2390.0,
                      loss_per_lot_at_stop=500.0)
    bars = pd.DataFrame([_bar("2026-12-14 09:15", 2400, 2401, 2398, 2399, spread=20),
                         _bar("2026-12-14 09:30", 2399, 2400, 2389.7, 2390, spread=20)])  # ask low 2389.9 <= 2390
    out = book.update(p, bars, point=0.01)
    assert p.entry == 2400 and out["exit_reason"] == "target" and out["net"] > 0


def test_paper_book_persists_and_report(tmp_path):
    book = PaperBook(str(tmp_path / "p.json"))
    book.open["k"] = PaperPosition("k", "XAUUSD", "s", 1, "t", 0.1, 1.0, 2.0, 10.0)
    book.save()
    assert PaperBook(str(tmp_path / "p.json")).open["k"].lots == 0.1
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "trades.jsonl").write_text("\n".join(json.dumps({"key": "X:s:M15", "net": n, "r_multiple": n / 50})
                                                 for n in (100, -50, -50, 150)))
    (logs / "signals.jsonl").write_text(json.dumps({"status": "shadow"}))
    rep = shadow_report(str(logs))
    assert rep["paper_trades"] == 4 and rep["by_strategy"]["X:s:M15"]["profit_factor"] == 2.5
