"""Phase 3 tests. MemoryBackend is a TEST DOUBLE serving generated bars; not broker data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from algotrade.connectors.base import MT5Backend, MT5Error
from algotrade.connectors.models import Bar, Timeframe
from algotrade.connectors.server_clock import ServerClock
from algotrade.market_data.clock_detect import detect_clock_rule
from algotrade.market_data.collector import collect, latest_bars
from algotrade.market_data.quality import check_bars
from algotrade.market_data.store import BarStore, bars_to_frame

# Mon 00:00 .. Fri 23:00 server time, daily break 23:00-24:00 (seconds after midnight, "0"=Sunday)
SESSIONS = {str(d): [(0, 23 * 3600)] for d in range(1, 6)}
SESSIONS.update({"0": [], "6": []})


class MemoryBackend(MT5Backend):
    name = "memory"

    def __init__(self, now: datetime, clock: str = "fixed:+120", holes: tuple[datetime, ...] = (), start_limit=None):
        self.clock = ServerClock(clock)
        self.now = now
        self.holes = {int(self.clock.to_server_epoch(h)) for h in holes}
        self.start_limit = start_limit
        self.calls = 0

    def _series(self, tf: Timeframe, a: datetime, b: datetime) -> list[Bar]:
        step = tf.minutes * 60
        s0 = self.clock.to_server_epoch(a)
        s0 -= s0 % step
        s1 = self.clock.to_server_epoch(min(b, self.now))
        out = []
        for e in range(s0, s1 + 1, step):
            wd, sod = ((e // 86400) + 4) % 7, e % 86400
            if not any(lo <= sod < hi for lo, hi in SESSIONS[str(wd)]) or e in self.holes:
                continue
            t = self.clock.to_utc(e)
            if self.start_limit and t < self.start_limit:
                continue
            px = 2000 + (e % 7919) / 10
            out.append(Bar(time=t, open=px, high=px + 1, low=px - 1, close=px + .5, tick_volume=10, spread=20,
                           server_epoch=e))
        return out

    def rates_range(self, symbol, timeframe, date_from, date_to):
        self.calls += 1
        return self._series(timeframe, date_from, date_to)

    def rates(self, symbol, timeframe, start_pos, count):
        bars = self._series(timeframe, self.now - timedelta(minutes=timeframe.minutes * (count + 2000)), self.now)
        bars = bars[: len(bars) - start_pos] if start_pos else bars
        return bars[-count:]

    # unused interface methods
    def connect(self): ...
    def shutdown(self): ...
    def is_alive(self): return True
    def terminal_info(self): raise NotImplementedError
    def account_info(self): raise NotImplementedError
    def symbols(self): return ["XAUUSD"]
    def symbol_info(self, s): raise NotImplementedError
    def symbol_select(self, s, enable=True): return True
    def tick(self, s): raise NotImplementedError
    def ticks_range(self, s, a, b): return []
    def positions(self, symbol=None): return []
    def orders(self, symbol=None): return []
    def history_deals(self, a, b): return []
    def order_check(self, r): raise NotImplementedError
    def order_send(self, r): raise NotImplementedError


NOW = datetime(2026, 12, 9, 14, 7, tzinfo=timezone.utc)  # Wednesday


def test_store_upsert_is_idempotent(tmp_path):
    store = BarStore(tmp_path)
    b = MemoryBackend(NOW)._series(Timeframe.H1, NOW - timedelta(days=3), NOW)
    df = bars_to_frame(b)
    store.write("XAUUSD", Timeframe.H1, df)
    store.write("XAUUSD", Timeframe.H1, df)
    changed = df.iloc[-1:].assign(close=1.0)
    store.write("XAUUSD", Timeframe.H1, changed)
    out = store.read("XAUUSD", Timeframe.H1)
    assert len(out) == len(df) and out["time"].is_unique and out["close"].iloc[-1] == 1.0
    assert str(out["time"].dt.tz) == "UTC"


def test_collect_excludes_forming_bar_and_is_incremental(tmp_path):
    store = BarStore(tmp_path)
    be = MemoryBackend(NOW)
    r1 = collect(be, store, "XAUUSD", Timeframe.M15, years=0.05, now=NOW, window_bars=500)
    stored = store.read("XAUUSD", Timeframe.M15)
    forming = be.rates("XAUUSD", Timeframe.M15, 0, 1)[-1]
    assert stored["time"].max() < forming.time and r1.errors == []
    assert r1.windows > 1  # chunked
    later = NOW + timedelta(hours=2)
    be.now = later
    r2 = collect(be, store, "XAUUSD", Timeframe.M15, years=0.05, now=later, window_bars=500)
    after = store.read("XAUUSD", Timeframe.M15)
    assert after["time"].is_unique and len(after) == len(stored) + 8
    assert r2.windows == 1


def test_short_history_is_reported_not_padded(tmp_path):
    store = BarStore(tmp_path)
    be = MemoryBackend(NOW, start_limit=NOW - timedelta(days=30))
    r = collect(be, store, "XAUUSD", Timeframe.H1, years=1, now=NOW)
    assert r.first_stored >= NOW - timedelta(days=30)
    assert any("Max bars in chart" in n for n in r.notes)


def test_window_errors_are_reported(tmp_path):
    class Broken(MemoryBackend):
        def rates_range(self, *a):
            raise MT5Error("CopyRates failed err 4401")
    r = collect(Broken(NOW), BarStore(tmp_path), "XAUUSD", Timeframe.H1, years=0.01, now=NOW, retry_sleep_s=0)
    assert r.errors and "4401" in r.errors[0] and r.rows_fetched == 0


def test_latest_bars_split():
    done, forming = latest_bars(MemoryBackend(NOW), "XAUUSD", Timeframe.M15, n=10)
    assert len(done) == 10 and forming is not None and done["time"].max() < forming.time


def test_quality_classifies_closures_vs_missing():
    hole = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)  # Tuesday, in session
    be = MemoryBackend(NOW, holes=(hole,))
    df = bars_to_frame(be._series(Timeframe.H1, NOW - timedelta(days=10), NOW))
    rep = check_bars(df, "XAUUSD", Timeframe.H1, SESSIONS)
    assert rep.ok and rep.duplicates == 0
    assert rep.missing_bars["missing"] == 1
    assert rep.missing_bars["closed"] > 48  # weekend + daily breaks
    assert rep.missing_runs[0]["bars"] == 1 and rep.missing_runs[0]["server_start"].startswith("2026-12-08T12")
    assert rep.real_volume_available is False


def test_quality_without_sessions_says_unknown():
    df = bars_to_frame(MemoryBackend(NOW)._series(Timeframe.H1, NOW - timedelta(days=5), NOW))
    rep = check_bars(df, "XAUUSD", Timeframe.H1, None)
    assert rep.missing_bars["unknown"] > 0 and rep.missing_bars["closed"] == 0


def test_quality_flags_bad_ohlc_and_duplicates():
    df = bars_to_frame(MemoryBackend(NOW)._series(Timeframe.H1, NOW - timedelta(days=2), NOW))
    df.loc[3, "high"] = df.loc[3, "low"] - 5
    df = pd.concat([df, df.iloc[[5]]]).sort_values("time")
    rep = check_bars(df, "XAUUSD", Timeframe.H1, SESSIONS)
    assert rep.ohlc_violations == 1 and rep.duplicates == 1 and not rep.ok


def _weekly_open_series(rule: str, weeks: int = 70) -> np.ndarray:
    """Server epochs of H1 bars for a market opening Sunday 17:00 New York, under a clock rule."""
    clock = ServerClock(rule)
    ny = __import__("zoneinfo").ZoneInfo("America/New_York")
    eps = []
    first_sunday = datetime(2025, 6, 1, 17, 0, tzinfo=ny)
    for w in range(weeks):
        open_ny = (first_sunday + timedelta(weeks=w)).replace(tzinfo=None).replace(tzinfo=ny)
        start = open_ny.astimezone(timezone.utc)
        for h in range(0, 24 * 5 - 1):
            eps.append(clock.to_server_epoch(start + timedelta(hours=h)))
    return np.array(eps)


@pytest.mark.parametrize("rule,expected", [
    ("ny_close", "ny_close"), ("fixed:+120", "fixed"), ("tz:Europe/Athens", "tz:Europe/Athens")])
def test_clock_detection(rule, expected):
    assert detect_clock_rule(_weekly_open_series(rule))["suggestion"] == expected


def test_clock_detection_needs_both_seasons():
    assert detect_clock_rule(_weekly_open_series("ny_close", weeks=8))["suggestion"] is None


def test_duckdb_view(tmp_path):
    store = BarStore(tmp_path)
    store.write("XAUUSD", Timeframe.H1, bars_to_frame(MemoryBackend(NOW)._series(Timeframe.H1, NOW - timedelta(days=3), NOW)))
    con = store.duckdb()
    n, sym, tf = con.execute("select count(*), any_value(symbol), any_value(tf) from bars").fetchone()
    assert n > 0 and sym == "XAUUSD" and tf == "H1"


def test_renormalize_uses_raw_server_time(tmp_path):
    store = BarStore(tmp_path)
    summer = datetime(2026, 7, 7, 10, 0, tzinfo=timezone.utc)
    be = MemoryBackend(summer, clock="fixed:+120")  # stored with a wrong constant +2h
    store.write("XAUUSD", Timeframe.H1, bars_to_frame(be._series(Timeframe.H1, summer - timedelta(days=2), summer)))
    before = store.read("XAUUSD", Timeframe.H1)
    store.renormalize("XAUUSD", Timeframe.H1, ServerClock("tz:Europe/Athens").to_utc)  # EEST = +3h in July
    after = store.read("XAUUSD", Timeframe.H1)
    assert len(after) == len(before)
    assert ((before["time"] - after["time"]).dt.total_seconds() == 3600).all()
    assert (after["server_epoch"] == before["server_epoch"]).all()
