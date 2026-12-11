"""Incremental, chunked download of broker bars into the Parquet store.

* First run fetches ``years`` of history (default 3) where the broker/terminal has it.
* Later runs resume from the last stored bar (re-fetching it, so a bar that was stored as
  complete is overwritten with the broker's final values).
* The forming bar is never stored.
* History shorter than requested is reported, not padded. MT5 limits history to the
  terminal's "Max bars in chart" (Tools > Options > Charts) and to what the broker serves.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pandas as pd

from ..connectors.base import MT5Backend, MT5Error
from ..connectors.models import Bar, Timeframe
from .store import BarStore, bars_to_frame

log = logging.getLogger("algotrade.collector")

WINDOW_BARS = 20_000  # bars per request; M1 -> ~14 days (~1.6 MB of JSON)


@dataclass
class CollectResult:
    symbol: str
    timeframe: str
    requested_start: datetime
    first_stored: datetime | None = None
    last_stored: datetime | None = None
    rows_fetched: int = 0
    windows: int = 0
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def forming_bar(backend: MT5Backend, symbol: str, tf: Timeframe) -> Bar | None:
    bars = backend.rates(symbol, tf, 0, 1)
    return bars[-1] if bars else None


def latest_bars(backend: MT5Backend, symbol: str, tf: Timeframe, n: int = 200) -> tuple[pd.DataFrame, Bar | None]:
    """(last n completed bars, currently forming bar) straight from the terminal."""
    bars = backend.rates(symbol, tf, 0, n + 1)
    if not bars:
        return bars_to_frame([]), None
    return bars_to_frame(bars[:-1]), bars[-1]


def collect(backend: MT5Backend, store: BarStore, symbol: str, tf: Timeframe, years: float = 3.0,
            now: datetime | None = None, window_bars: int = WINDOW_BARS, retry_sleep_s: float = 2.0) -> CollectResult:
    now = now or datetime.now(timezone.utc)
    last = store.last_time(symbol, tf)
    requested = (now - timedelta(days=365.25 * years)) if last is None else last.to_pydatetime()
    res = CollectResult(symbol, tf.value, requested)

    forming = forming_bar(backend, symbol, tf)
    cutoff = forming.time if forming is not None else now
    step = timedelta(minutes=tf.minutes * window_bars)
    a = requested
    while a < cutoff:
        b = min(a + step, cutoff)
        res.windows += 1
        bars: list[Bar] = []
        for attempt in (1, 2):  # terminal may still be syncing history on the first ask
            try:
                bars = backend.rates_range(symbol, tf, a, b)
                break
            except MT5Error as exc:
                if attempt == 2:
                    res.errors.append(f"{a.isoformat()}..{b.isoformat()}: {exc}")
                else:
                    time.sleep(retry_sleep_s)
        done = [x for x in bars if x.time < cutoff]
        if done:
            res.rows_fetched += store.write(symbol, tf, bars_to_frame(done))
        a = b

    stored = store.read(symbol, tf)
    if not stored.empty:
        res.first_stored = stored["time"].iloc[0].to_pydatetime()
        res.last_stored = stored["time"].iloc[-1].to_pydatetime()
        slack = timedelta(days=4)  # weekends/holidays at the very start of the range
        if last is None and res.first_stored > requested + slack:
            res.notes.append(
                f"history starts {res.first_stored.date()} not {requested.date()}: broker/terminal limit. "
                "Raise Tools > Options > Charts > 'Max bars in chart' to Unlimited and re-run; "
                "if it does not move, the broker does not serve older data for this timeframe.")
    else:
        res.notes.append("no completed bars returned")
    log.info("%s %s: %d rows in %d windows, stored %s..%s", symbol, tf.value, res.rows_fetched, res.windows,
             res.first_stored, res.last_stored)
    return res
