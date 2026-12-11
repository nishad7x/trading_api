"""Smart Money Concepts, defined precisely enough to test.

SMC terms are used loosely in trading media. Here each has one written, configurable
definition, and every output at bar t is computable at the close of bar t.

Swing high (left=L, right=R)
    high[i] > max(high[i-L:i]) and high[i] >= max(high[i+1:i+R+1]).
    It is only *known* at bar i+R, so it is reported at the confirmation bar
    (columns ``swing_high``/``swing_high_idx``). Swing lows mirror this.
Break of Structure (BOS) / Change of Character (CHoCH)
    A bar CLOSES beyond the most recent confirmed, not-yet-broken swing level.
    Bullish break: close > last swing high. It is a CHoCH if the prevailing structure
    was bearish (last break was bearish), otherwise a BOS. Each swing level breaks once.
Fair Value Gap (three bars i-2, i-1, i)
    bullish: low[i] > high[i-2] (gap = [high[i-2], low[i]]), bearish: high[i] < low[i-2].
    Gaps smaller than ``fvg_min_atr`` x ATR are ignored.
Order block
    On a bullish break at bar t: the last bearish candle (close < open) between the swing low
    that started the up-leg and bar t. Zone = that candle's [low, high]. Bearish mirrors this.
Liquidity sweep
    bearish sweep: high[t] > last confirmed swing high but close[t] <= it (wick through, close back).
    bullish sweep mirrors with swing lows.
Premium / discount
    position of close within [last swing low, last swing high]; > 0.5 premium, < 0.5 discount.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..indicators import atr


@dataclass(frozen=True)
class SMCConfig:
    swing_left: int = 3
    swing_right: int = 3
    fvg_min_atr: float = 0.1
    atr_period: int = 14


def swings(df: pd.DataFrame, cfg: SMCConfig = SMCConfig()) -> pd.DataFrame:
    h, lo = df["high"].to_numpy(), df["low"].to_numpy()
    n, L, R = len(df), cfg.swing_left, cfg.swing_right
    sh, shi = np.full(n, np.nan), np.full(n, -1)
    sl, sli = np.full(n, np.nan), np.full(n, -1)
    for i in range(L, n - R):
        if h[i] > h[i - L:i].max() and h[i] >= h[i + 1:i + R + 1].max():
            sh[i + R], shi[i + R] = h[i], i
        if lo[i] < lo[i - L:i].min() and lo[i] <= lo[i + 1:i + R + 1].min():
            sl[i + R], sli[i + R] = lo[i], i
    return pd.DataFrame({"swing_high": sh, "swing_high_idx": shi, "swing_low": sl, "swing_low_idx": sli},
                        index=df.index)


def market_structure(df: pd.DataFrame, cfg: SMCConfig = SMCConfig()) -> pd.DataFrame:
    """Columns: event (+1 bullish break, -1 bearish, 0), kind ('BOS'/'CHoCH'/''), level, trend,
    last_swing_high, last_swing_low (confirmed levels known at that bar)."""
    sw = swings(df, cfg)
    close = df["close"].to_numpy()
    n = len(df)
    event, kind, level = np.zeros(n, int), np.full(n, "", dtype=object), np.full(n, np.nan)
    trend = np.zeros(n, int)
    lsh, lsl = np.full(n, np.nan), np.full(n, np.nan)
    lsh_i, lsl_i = np.full(n, -1), np.full(n, -1)
    cur_h = cur_l = np.nan
    cur_hi = cur_li = -1
    h_broken = l_broken = True
    tr = 0
    for t in range(n):
        if not np.isnan(sw["swing_high"].iat[t]):
            cur_h, cur_hi, h_broken = sw["swing_high"].iat[t], int(sw["swing_high_idx"].iat[t]), False
        if not np.isnan(sw["swing_low"].iat[t]):
            cur_l, cur_li, l_broken = sw["swing_low"].iat[t], int(sw["swing_low_idx"].iat[t]), False
        if not h_broken and close[t] > cur_h:
            event[t], level[t] = 1, cur_h
            kind[t] = "CHoCH" if tr == -1 else "BOS"
            tr, h_broken = 1, True
        elif not l_broken and close[t] < cur_l:
            event[t], level[t] = -1, cur_l
            kind[t] = "CHoCH" if tr == 1 else "BOS"
            tr, l_broken = -1, True
        trend[t] = tr
        lsh[t], lsl[t], lsh_i[t], lsl_i[t] = cur_h, cur_l, cur_hi, cur_li
    return pd.DataFrame({"event": event, "kind": kind, "level": level, "trend": trend, "last_swing_high": lsh,
                         "last_swing_low": lsl, "last_swing_high_idx": lsh_i, "last_swing_low_idx": lsl_i},
                        index=df.index)


def fair_value_gaps(df: pd.DataFrame, cfg: SMCConfig = SMCConfig()) -> pd.DataFrame:
    h, lo = df["high"], df["low"]
    min_gap = cfg.fvg_min_atr * atr(df, cfg.atr_period) if cfg.fvg_min_atr > 0 else 0.0
    bull = (lo > h.shift(2)) & ((lo - h.shift(2)) >= min_gap)  # NaN ATR during warm-up -> no FVG
    bear = (h < lo.shift(2)) & ((lo.shift(2) - h) >= min_gap)
    return pd.DataFrame({
        "fvg": np.where(bull, 1, np.where(bear, -1, 0)),
        "fvg_bottom": np.where(bull, h.shift(2), np.where(bear, h, np.nan)),
        "fvg_top": np.where(bull, lo, np.where(bear, lo.shift(2), np.nan)),
    }, index=df.index)


def order_blocks(df: pd.DataFrame, ms: pd.DataFrame | None = None, cfg: SMCConfig = SMCConfig()) -> pd.DataFrame:
    """Order block created at each structure break (row of the break), or NaN."""
    ms = market_structure(df, cfg) if ms is None else ms
    o, c, h, lo = (df[k].to_numpy() for k in ("open", "close", "high", "low"))
    n = len(df)
    ob, top, bot, src = np.zeros(n, int), np.full(n, np.nan), np.full(n, np.nan), np.full(n, -1)
    for t in np.nonzero(ms["event"].to_numpy())[0]:
        e = ms["event"].iat[t]
        start = int(ms["last_swing_low_idx"].iat[t] if e == 1 else ms["last_swing_high_idx"].iat[t])
        if start < 0:
            continue
        for j in range(t - 1, start - 1, -1):
            if (e == 1 and c[j] < o[j]) or (e == -1 and c[j] > o[j]):
                ob[t], top[t], bot[t], src[t] = e, h[j], lo[j], j
                break
    return pd.DataFrame({"ob": ob, "ob_top": top, "ob_bottom": bot, "ob_candle_idx": src}, index=df.index)


def liquidity_sweeps(df: pd.DataFrame, ms: pd.DataFrame | None = None, cfg: SMCConfig = SMCConfig()) -> pd.Series:
    """-1 bearish sweep of a swing high, +1 bullish sweep of a swing low, else 0.

    Uses the swing levels known at the PREVIOUS bar so the swept level pre-dates the sweep.
    """
    ms = market_structure(df, cfg) if ms is None else ms
    sh, sl = ms["last_swing_high"].shift(), ms["last_swing_low"].shift()
    bear = (df["high"] > sh) & (df["close"] <= sh)
    bull = (df["low"] < sl) & (df["close"] >= sl)
    return pd.Series(np.where(bear, -1, np.where(bull, 1, 0)), index=df.index, name="sweep")


def premium_discount(df: pd.DataFrame, ms: pd.DataFrame | None = None, cfg: SMCConfig = SMCConfig()) -> pd.Series:
    ms = market_structure(df, cfg) if ms is None else ms
    rng = ms["last_swing_high"] - ms["last_swing_low"]
    return ((df["close"] - ms["last_swing_low"]) / rng.where(rng > 0)).rename("range_position")
