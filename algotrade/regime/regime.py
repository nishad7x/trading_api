"""Deterministic regime labels used to break results down and to filter strategies.

trend     ``trend_up`` / ``trend_down`` when ADX >= adx_trend and EMA(fast) is on the same side of
          EMA(slow) as the close; ``range`` when ADX < adx_range; otherwise ``transition``.
volatility ATR(n) as a percentile of its own trailing ``vol_window`` values (causal rolling rank):
          ``low`` < 0.33 <= ``normal`` <= 0.67 < ``high``. ``unknown`` during warm-up.
session   from the bar's UTC open hour (fixed UTC hours, not DST-adjusted, see SESSIONS).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..indicators import adx, atr, ema

# UTC hours [start, end). London/New York open shift by 1h with DST; these are the
# winter-time boundaries and are labels for reporting, not exchange calendars.
SESSIONS: tuple[tuple[str, int, int], ...] = (
    ("asia", 0, 7), ("london", 7, 13), ("london_ny_overlap", 13, 16), ("new_york", 16, 21), ("late", 21, 24))


def session_of(times: pd.Series) -> pd.Series:
    hours = pd.to_datetime(times).dt.hour.to_numpy()
    out = np.full(len(hours), "late", dtype=object)
    for name, a, b in SESSIONS:
        out[(hours >= a) & (hours < b)] = name
    return pd.Series(out, index=times.index, name="session")


@dataclass(frozen=True)
class RegimeConfig:
    adx_period: int = 14
    adx_trend: float = 25.0
    adx_range: float = 20.0
    ema_fast: int = 50
    ema_slow: int = 200
    atr_period: int = 14
    vol_window: int = 2000
    vol_min_periods: int = 200


def classify_regime(df: pd.DataFrame, cfg: RegimeConfig = RegimeConfig()) -> pd.DataFrame:
    a = adx(df, cfg.adx_period)["adx"]
    f, s = ema(df["close"], cfg.ema_fast), ema(df["close"], cfg.ema_slow)
    up = (f > s) & (df["close"] > s)
    dn = (f < s) & (df["close"] < s)
    trend = np.select([a.isna() | s.isna(), (a >= cfg.adx_trend) & up, (a >= cfg.adx_trend) & dn, a < cfg.adx_range],
                      ["unknown", "trend_up", "trend_down", "range"], "transition")
    pct = atr(df, cfg.atr_period).rolling(cfg.vol_window, min_periods=cfg.vol_min_periods).rank(pct=True)
    vol = np.select([pct.isna(), pct < 1 / 3, pct > 2 / 3], ["unknown", "low", "high"], "normal")
    return pd.DataFrame({"trend_regime": trend, "vol_regime": vol, "vol_pct": pct, "adx": a,
                         "session": session_of(df["time"])}, index=df.index)
