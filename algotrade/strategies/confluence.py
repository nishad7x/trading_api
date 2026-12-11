"""A* confluence framework.

A setup needs a DIRECTION and a TRIGGER, then is graded by how many independent factors agree.

Direction (mandatory)  higher-timeframe trend proxy: close and EMA(fast) both above EMA(slow) for
                       longs (below for shorts). On M15, EMA 50/200 ~ H1 EMA 12/50.
Trigger (mandatory)    momentum candle: close beyond the previous bar's high (long) / low (short)
                       after a pullback (low touched EMA(fast) or the discount half of the swing
                       range within the last ``pullback_bars`` bars).
Graded factors (1 point each)
  structure   last confirmed SMC break (BOS/CHoCH) agrees with the direction
  location    pullback reached discount (<0.5 of swing range) for longs / premium for shorts
  liquidity   a liquidity sweep in the trade direction within ``pullback_bars`` bars
  momentum    RSI on the right side of 50 and MACD histogram rising (falling for shorts)
  strength    ADX >= ``adx_min`` (market is moving, not dead)
  volume      relative TICK volume (vs the same time of day) >= ``rvol_min``   [only if use_volume]
Rejection rule (hard veto, before grading)
  momentum contradiction: RSI on the wrong side of 50 -> rejected;
  if use_volume: relative tick volume < ``rvol_veto`` (no participation) -> rejected.
Grades (by points missing from the maximum): A* = 0 missing, A = 1, B = 2, C = more.
Only grades at or above ``min_grade`` are traded. ``use_volume=False`` is the no-volume baseline
for the A/B test: same logic, the volume factor and volume veto removed.

Tick volume counts price changes at the broker, not exchange-traded contracts, so the "volume"
factor is an activity proxy, not verified order flow.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..indicators import adx, ema, macd, relative_volume, rsi
from ..market_structure import SMCConfig, liquidity_sweeps, market_structure, premium_discount
from .base import Strategy

GRADES = ("A*", "A", "B", "C")


@dataclass
class ConfluenceStrategy(Strategy):
    ema_fast: int = 50
    ema_slow: int = 200
    swing: int = 3
    pullback_bars: int = 6
    rsi_period: int = 14
    adx_min: float = 20.0
    use_volume: bool = True
    rvol_min: float = 1.2
    rvol_veto: float = 0.7
    min_grade: str = "A"
    name: str = "confluence"
    family: str = "confluence"

    def grade_frame(self, df: pd.DataFrame) -> pd.DataFrame:
        """Per-bar direction, factor flags, score and grade (for explainability and the A/B test)."""
        c = df["close"]
        f, s = ema(c, self.ema_fast), ema(c, self.ema_slow)
        bias = pd.Series(np.where((c > s) & (f > s), 1, np.where((c < s) & (f < s), -1, 0)), index=df.index)
        ms = market_structure(df, SMCConfig(swing_left=self.swing, swing_right=self.swing))
        pos = premium_discount(df, ms)
        sweep = liquidity_sweeps(df, ms)
        w = self.pullback_bars
        touched_ema_long = (df["low"] <= f).astype(int).rolling(w, min_periods=1).max().astype(bool)
        touched_ema_short = (df["high"] >= f).astype(int).rolling(w, min_periods=1).max().astype(bool)
        disc = (pos < 0.5).astype(int).rolling(w, min_periods=1).max().astype(bool)
        prem = (pos > 0.5).astype(int).rolling(w, min_periods=1).max().astype(bool)
        sweep_up = (sweep == 1).astype(int).rolling(w, min_periods=1).max().astype(bool)
        sweep_dn = (sweep == -1).astype(int).rolling(w, min_periods=1).max().astype(bool)
        trig_long = (bias == 1) & (c > df["high"].shift()) & (touched_ema_long | disc)
        trig_short = (bias == -1) & (c < df["low"].shift()) & (touched_ema_short | prem)
        direction = pd.Series(np.where(trig_long, 1, np.where(trig_short, -1, 0)), index=df.index)

        r = rsi(c, self.rsi_period)
        hist = macd(c)["hist"]
        ax = adx(df)["adx"]
        tod = pd.to_datetime(df["time"]).dt.strftime("%H:%M")
        rv = relative_volume(df["tick_volume"], 20, by=tod)
        d = direction
        fac = pd.DataFrame({
            "structure": ms["trend"] == d,
            "location": np.where(d == 1, disc, prem),
            "liquidity": np.where(d == 1, sweep_up, sweep_dn),
            "momentum": ((d == 1) & (r > 50) & (hist > hist.shift())) | ((d == -1) & (r < 50) & (hist < hist.shift())),
            "strength": ax >= self.adx_min,
        }, index=df.index).astype(bool)
        if self.use_volume:
            fac["volume"] = rv >= self.rvol_min
        veto = ((d == 1) & (r < 50)) | ((d == -1) & (r > 50)) | r.isna() | s.isna()
        veto_reason = pd.Series(np.where(veto, "momentum contradicts direction", ""), index=df.index, dtype=object)
        if self.use_volume:
            low_vol = (rv < self.rvol_veto) | rv.isna()
            veto_reason = veto_reason.where(~(low_vol & ~veto), "tick-volume participation too low")
            veto = veto | low_vol
        score = fac.sum(axis=1)
        missing = fac.shape[1] - score
        grade = pd.Series(np.select([missing == 0, missing == 1, missing == 2], ["A*", "A", "B"], "C"), index=df.index)
        out = fac.copy()
        out["direction"], out["score"], out["max_score"], out["grade"] = d, score, fac.shape[1], grade
        out["vetoed"], out["veto_reason"], out["rel_tick_volume"] = veto & (d != 0), veto_reason.where(d != 0, ""), rv
        return out

    def raw_signal(self, df):
        g = self.grade_frame(df)
        ok = (g["direction"] != 0) & ~g["vetoed"] & (g["grade"].map(GRADES.index) <= GRADES.index(self.min_grade))
        sig = g["direction"].where(ok, 0)
        factors = [c for c in ("structure", "location", "liquidity", "momentum", "strength", "volume") if c in g]
        reason = g.apply(lambda r: f"{r['grade']} ({r['score']}/{r['max_score']}): +" + ",".join(
            f for f in factors if r[f]) + ("; missing " + ",".join(f for f in factors if not r[f])
                                           if r["score"] < r["max_score"] else ""), axis=1) if ok.any() else \
            pd.Series("", index=df.index)
        return sig, reason.where(ok, "")
