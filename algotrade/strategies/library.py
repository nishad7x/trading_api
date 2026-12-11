"""First strategy set (trend, mean reversion, breakout, SMC). Parameters are starting
hypotheses to be validated out of sample, not tuned values."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..indicators import adx, atr, bollinger, donchian, ema, rsi, supertrend, vwap_session, zscore
from ..market_structure import SMCConfig, market_structure
from .base import Strategy, cross_down, cross_up


@dataclass
class EMACrossover(Strategy):
    fast: int = 20
    slow: int = 50
    name: str = "ema_crossover"
    family: str = "trend"

    def raw_signal(self, df):
        f, s = ema(df["close"], self.fast), ema(df["close"], self.slow)
        sig = np.where(cross_up(f, s), 1, np.where(cross_down(f, s), -1, 0))
        reason = pd.Series(np.where(sig == 1, f"EMA{self.fast} crossed above EMA{self.slow}",
                                    f"EMA{self.fast} crossed below EMA{self.slow}"), index=df.index)
        return pd.Series(sig, index=df.index), reason


@dataclass
class ADXTrend(Strategy):
    period: int = 14
    threshold: float = 25.0
    name: str = "adx_trend"
    family: str = "trend"

    def raw_signal(self, df):
        a = adx(df, self.period)
        strong = a["adx"] > self.threshold
        up = strong & cross_up(a["plus_di"], a["minus_di"])
        dn = strong & cross_down(a["plus_di"], a["minus_di"])
        sig = pd.Series(np.where(up, 1, np.where(dn, -1, 0)), index=df.index)
        return sig, pd.Series(f"DI cross with ADX>{self.threshold}", index=df.index)


@dataclass
class SupertrendFlip(Strategy):
    period: int = 10
    mult: float = 3.0
    name: str = "supertrend"
    family: str = "trend"

    def raw_signal(self, df):
        d = supertrend(df, self.period, self.mult)["direction"]
        sig = pd.Series(np.where((d == 1) & (d.shift() == -1), 1, np.where((d == -1) & (d.shift() == 1), -1, 0)),
                        index=df.index)
        return sig, pd.Series("Supertrend direction flip", index=df.index)


@dataclass
class DonchianBreakout(Strategy):
    period: int = 20
    name: str = "donchian_breakout"
    family: str = "breakout"

    def raw_signal(self, df):
        ch = donchian(df, self.period)
        up = (df["close"] > ch["upper"]) & (df["close"].shift() <= ch["upper"].shift())
        dn = (df["close"] < ch["lower"]) & (df["close"].shift() >= ch["lower"].shift())
        sig = pd.Series(np.where(up, 1, np.where(dn, -1, 0)), index=df.index)
        return sig, pd.Series(f"close broke {self.period}-bar channel", index=df.index)


@dataclass
class RSIReversal(Strategy):
    period: int = 14
    low: float = 30.0
    high: float = 70.0
    tp_rr: float = 1.5
    name: str = "rsi_reversal"
    family: str = "mean_reversion"

    def raw_signal(self, df):
        r = rsi(df["close"], self.period)
        sig = pd.Series(np.where(cross_up(r, self.low), 1, np.where(cross_down(r, self.high), -1, 0)), index=df.index)
        return sig, pd.Series(f"RSI{self.period} left {self.low}/{self.high} extreme", index=df.index)


@dataclass
class BollingerReversion(Strategy):
    period: int = 20
    k: float = 2.0
    tp_rr: float = 1.5
    name: str = "bollinger_reversion"
    family: str = "mean_reversion"

    def raw_signal(self, df):
        b = bollinger(df["close"], self.period, self.k)
        sig = pd.Series(np.where(cross_up(df["close"], b["lower"]), 1,
                                 np.where(cross_down(df["close"], b["upper"]), -1, 0)), index=df.index)
        return sig, pd.Series("close re-entered Bollinger band", index=df.index)


@dataclass
class ZScoreReversion(Strategy):
    period: int = 50
    entry: float = 2.0
    tp_rr: float = 1.5
    name: str = "zscore_reversion"
    family: str = "mean_reversion"

    def raw_signal(self, df):
        z = zscore(df["close"], self.period)
        sig = pd.Series(np.where(cross_up(z, -self.entry), 1, np.where(cross_down(z, self.entry), -1, 0)),
                        index=df.index)
        return sig, pd.Series(f"z-score back inside +/-{self.entry}", index=df.index)


@dataclass
class StructureBreak(Strategy):
    """Trade in the direction of a BOS/CHoCH (SMC). Deterministic definitions in market_structure.smc."""
    swing: int = 3
    only_choch: bool = False
    name: str = "smc_structure_break"
    family: str = "smc"

    def raw_signal(self, df):
        ms = market_structure(df, SMCConfig(swing_left=self.swing, swing_right=self.swing))
        ok = ms["kind"].eq("CHoCH") if self.only_choch else ms["kind"].ne("")
        sig = pd.Series(np.where(ok, ms["event"], 0), index=df.index)
        reason = ms["kind"] + np.where(ms["event"] > 0, " bullish", " bearish") + " at " + ms["level"].round(2).astype(str)
        return sig, reason


@dataclass
class SessionBreakout(Strategy):
    """Asia-range breakout: build the high/low of the UTC Asia session (00:00-07:00) and trade the
    first M15 close outside it during London (07:00-11:00 UTC). One signal per side per day."""
    range_end_hour: int = 7
    trade_until_hour: int = 11
    name: str = "session_breakout"
    family: str = "session"

    def raw_signal(self, df):
        t = pd.to_datetime(df["time"])
        day, hour = t.dt.normalize(), t.dt.hour
        in_range = hour < self.range_end_hour
        hi = df["high"].where(in_range).groupby(day.values).transform("max")
        lo = df["low"].where(in_range).groupby(day.values).transform("min")
        # the range is only complete after range_end_hour, so it is only used then (no look-ahead)
        window = (hour >= self.range_end_hour) & (hour < self.trade_until_hour)
        above, below = window & (df["close"] > hi), window & (df["close"] < lo)
        up = above & (above.astype(int).groupby(day.values).cumsum() == 1)  # first close above, per day
        dn = below & (below.astype(int).groupby(day.values).cumsum() == 1)
        sig = pd.Series(np.where(up, 1, np.where(dn, -1, 0)), index=df.index)
        return sig, pd.Series("close broke the Asia-session range", index=df.index)


@dataclass
class VWAPReversion(Strategy):
    """Fade stretches from the (tick-volume weighted) daily VWAP: enter when price comes back inside
    ``k`` ATRs of VWAP after being beyond it. Tick-volume VWAP is an activity proxy, not exchange VWAP."""
    k: float = 2.0
    tp_rr: float = 1.5
    name: str = "vwap_reversion"
    family: str = "volume"

    def raw_signal(self, df):
        day = pd.to_datetime(df["time"]).dt.normalize()
        dev = (df["close"] - vwap_session(df, day)) / atr(df, self.atr_period)
        sig = pd.Series(np.where(cross_up(dev, -self.k), 1, np.where(cross_down(dev, self.k), -1, 0)), index=df.index)
        return sig, pd.Series(f"price back within {self.k} ATR of session VWAP (tick-volume weighted)", index=df.index)


@dataclass
class VolatilitySqueeze(Strategy):
    """Bollinger bandwidth in the lowest ``squeeze_pct`` of its trailing window, then a Donchian break."""
    bb_period: int = 20
    squeeze_pct: float = 0.2
    lookback: int = 500
    channel: int = 20
    name: str = "volatility_squeeze"
    family: str = "volatility"

    def raw_signal(self, df):
        b = bollinger(df["close"], self.bb_period)
        width = (b["upper"] - b["lower"]) / b["mid"]
        squeezed = (width.rolling(self.lookback, min_periods=100).rank(pct=True) <= self.squeeze_pct).shift(fill_value=False)
        recent = squeezed.astype(int).rolling(5, min_periods=1).max().astype(bool)
        ch = donchian(df, self.channel)
        up = recent & (df["close"] > ch["upper"])
        dn = recent & (df["close"] < ch["lower"])
        sig = pd.Series(np.where(up, 1, np.where(dn, -1, 0)), index=df.index)
        return sig, pd.Series("breakout after a Bollinger squeeze", index=df.index)


from .confluence import ConfluenceStrategy  # noqa: E402


REGISTRY: dict[str, type[Strategy]] = {c.name: c for c in (  # type: ignore[misc]
    EMACrossover, ADXTrend, SupertrendFlip, DonchianBreakout, RSIReversal, BollingerReversion, ZScoreReversion,
    StructureBreak, SessionBreakout, VWAPReversion, VolatilitySqueeze, ConfluenceStrategy)}
