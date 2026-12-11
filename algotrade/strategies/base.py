"""Strategy interface.

``generate(df)`` returns a DataFrame aligned to ``df`` with:
    signal  +1 buy / -1 sell / 0 none, decided at the CLOSE of that bar
    sl, tp  absolute prices for the stop-loss (mandatory) and take-profit
    reason  human-readable explanation (positive and negative factors)

Rule: row t may only use rows <= t. ``tests/unit/test_strategies.py`` enforces this for
every registered strategy by checking that appending future bars never changes past rows.
"""
from __future__ import annotations

import abc
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from ..indicators import atr


@dataclass
class Strategy(abc.ABC):
    atr_period: int = 14
    sl_atr: float = 1.5
    tp_rr: float = 2.0
    # Optional filters, applied after the raw signal: only keep signals whose bar falls in one of
    # these UTC sessions / trend regimes (see algotrade.regime). Empty = no filter.
    sessions: tuple = ()
    regimes: tuple = ()

    name: str = "abstract"
    family: str = ""

    @abc.abstractmethod
    def raw_signal(self, df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        """(signal series, reason series)."""

    def generate(self, df: pd.DataFrame) -> pd.DataFrame:
        sig, reason = self.raw_signal(df)
        sig = sig.fillna(0).astype(int)
        if self.sessions or self.regimes:
            from ..regime import classify_regime
            reg = classify_regime(df)
            keep = pd.Series(True, index=df.index)
            if self.sessions:
                keep &= reg["session"].isin(self.sessions)
            if self.regimes:
                keep &= reg["trend_regime"].isin(self.regimes)
            sig = sig.where(keep, 0)
        a = atr(df, self.atr_period)
        dist = self.sl_atr * a
        sl = np.where(sig == 1, df["close"] - dist, np.where(sig == -1, df["close"] + dist, np.nan))
        tp = np.where(sig == 1, df["close"] + self.tp_rr * dist, np.where(sig == -1, df["close"] - self.tp_rr * dist, np.nan))
        out = pd.DataFrame({"signal": sig, "sl": sl, "tp": tp, "reason": reason.where(sig != 0, "")}, index=df.index)
        out.loc[a.isna(), ["signal"]] = 0
        return out

    def params(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k not in ("name", "family")}


def cross_up(a: pd.Series, b: pd.Series | float) -> pd.Series:
    return (a > b) & (a.shift() <= (b.shift() if isinstance(b, pd.Series) else b))


def cross_down(a: pd.Series, b: pd.Series | float) -> pd.Series:
    return (a < b) & (a.shift() >= (b.shift() if isinstance(b, pd.Series) else b))
