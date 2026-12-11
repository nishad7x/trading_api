"""Indicator implementations on pandas Series/DataFrames with columns open/high/low/close/tick_volume.

Conventions:
* Wilder smoothing (alpha = 1/n) for RSI, ATR and ADX, as in most charting packages.
* Nothing is back-filled: the first rows are NaN until the window is full.
* Volume-based indicators use MT5 *tick volume* (count of price changes). It is a proxy for
  activity, not traded volume, and must not be presented as order flow.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up, down = d.clip(lower=0), (-d).clip(lower=0)
    rs = _wilder(up, n) / _wilder(down, n)
    out = 100 - 100 / (1 + rs)
    return out.where(_wilder(down, n) != 0, 100.0).where(_wilder(up, n).notna())


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = _wilder(true_range(df), n)
    pdi = 100 * _wilder(pd.Series(plus_dm, index=df.index), n) / tr
    mdi = 100 * _wilder(pd.Series(minus_dm, index=df.index), n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"plus_di": pdi, "minus_di": mdi, "adx": _wilder(dx, n)})


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    return pd.DataFrame({"mid": mid, "upper": mid + k * sd, "lower": mid - k * sd,
                         "pct_b": (close - (mid - k * sd)) / (2 * k * sd)})


def donchian(df: pd.DataFrame, n: int = 20, exclude_current: bool = True) -> pd.DataFrame:
    """Channel of the previous n bars (exclude_current=True) so a breakout of the current bar is testable."""
    h, lo = (df["high"].shift(), df["low"].shift()) if exclude_current else (df["high"], df["low"])
    up, dn = h.rolling(n, min_periods=n).max(), lo.rolling(n, min_periods=n).min()
    return pd.DataFrame({"upper": up, "lower": dn, "mid": (up + dn) / 2})


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> pd.DataFrame:
    a = atr(df, n).to_numpy()
    hl2 = ((df["high"] + df["low"]) / 2).to_numpy()
    close = df["close"].to_numpy()
    upper_b, lower_b = hl2 + mult * a, hl2 - mult * a
    fu, fl = np.full(len(df), np.nan), np.full(len(df), np.nan)
    st, direction = np.full(len(df), np.nan), np.zeros(len(df))
    for i in range(len(df)):
        if np.isnan(a[i]):
            continue
        if i == 0 or np.isnan(fu[i - 1]):
            fu[i], fl[i], direction[i] = upper_b[i], lower_b[i], 1
        else:
            fu[i] = upper_b[i] if (upper_b[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
            fl[i] = lower_b[i] if (lower_b[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
            if direction[i - 1] == 1:
                direction[i] = -1 if close[i] < fl[i] else 1
            else:
                direction[i] = 1 if close[i] > fu[i] else -1
        st[i] = fl[i] if direction[i] == 1 else fu[i]
    return pd.DataFrame({"supertrend": st, "direction": direction}, index=df.index)


def zscore(s: pd.Series, n: int = 50) -> pd.Series:
    m = s.rolling(n, min_periods=n).mean()
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return (s - m) / sd.replace(0, np.nan)


def vwap_session(df: pd.DataFrame, session_key: pd.Series) -> pd.Series:
    """Tick-volume-weighted average price, reset at each session (e.g. server date).

    Weighted by TICK volume: an activity-weighted average, not exchange VWAP.
    """
    tp = (df["high"] + df["low"] + df["close"]) / 3
    w = df["tick_volume"].astype(float)
    num = (tp * w).groupby(session_key.values).cumsum()
    den = w.groupby(session_key.values).cumsum()
    return (num / den.replace(0, np.nan)).set_axis(df.index)


def relative_volume(vol: pd.Series, n: int = 20, by: pd.Series | None = None) -> pd.Series:
    """Volume / average of the previous n values (same time-of-day bucket if ``by`` is given)."""
    v = vol.astype(float)
    if by is None:
        base = v.shift().rolling(n, min_periods=n).mean()
    else:
        base = v.groupby(by.values).transform(lambda x: x.shift().rolling(n, min_periods=n).mean())
    return v / base.replace(0, np.nan)


def realized_vol(close: pd.Series, n: int = 96) -> pd.Series:
    return np.log(close).diff().rolling(n, min_periods=n).std(ddof=0)
