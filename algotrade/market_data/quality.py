"""Data-quality checks. Report problems; never repair them by inventing bars.

Gap classification uses the broker's own trading sessions (``SymbolSpec.sessions_trade``,
seconds after midnight in *server* time, keyed by weekday "0"=Sunday):

* ``closed``   - the missing bar falls outside every trading session (weekends, daily breaks)
* ``missing``  - it falls inside a session: either a broker holiday (sessions do not list
                 holidays) or genuinely missing data. Listed by date so you can tell which.
* ``unknown``  - no session information available
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from ..connectors.models import Timeframe

MAX_GAP_ROWS = 100_000  # effectively all runs; the JSON report is for inspection


@dataclass
class QualityReport:
    symbol: str
    timeframe: str
    bars: int
    first: str | None
    last: str | None
    duplicates: int = 0
    non_monotonic: int = 0
    ohlc_violations: int = 0
    non_positive_prices: int = 0
    zero_tick_volume: int = 0
    real_volume_available: bool = False
    spread_points: dict[str, float] = field(default_factory=dict)
    missing_bars: dict[str, int] = field(default_factory=dict)
    missing_runs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.duplicates or self.non_monotonic or self.ohlc_violations or self.non_positive_prices)


def _weekday(epoch: np.ndarray) -> np.ndarray:
    return ((epoch // 86400) + 4) % 7  # 1970-01-01 was a Thursday; 0 = Sunday


def classify_missing(epochs: np.ndarray, sessions: dict[str, list[tuple[int, int]]] | None) -> np.ndarray:
    if not sessions or not any(sessions.values()):
        return np.full(len(epochs), "unknown", dtype=object)
    wd, sod = _weekday(epochs), epochs % 86400
    inside = np.zeros(len(epochs), dtype=bool)
    for day, spans in sessions.items():
        m = wd == int(day)
        for lo, hi in spans:
            inside |= m & (sod >= lo) & (sod < hi)
    return np.where(inside, "missing", "closed").astype(object)


def check_bars(df: pd.DataFrame, symbol: str, tf: Timeframe,
               sessions_trade: dict[str, list[tuple[int, int]]] | None = None) -> QualityReport:
    rep = QualityReport(symbol, tf.value, len(df), None, None)
    if df.empty:
        return rep
    rep.first, rep.last = str(df["time"].iloc[0]), str(df["time"].iloc[-1])
    rep.duplicates = int(df["time"].duplicated().sum())
    rep.non_monotonic = int((df["time"].diff().dt.total_seconds() <= 0).sum())
    hi_bad = df["high"] < df[["open", "close", "low"]].max(axis=1)
    lo_bad = df["low"] > df[["open", "close", "high"]].min(axis=1)
    rep.ohlc_violations = int((hi_bad | lo_bad).sum())
    rep.non_positive_prices = int((df[["open", "high", "low", "close"]] <= 0).any(axis=1).sum())
    rep.zero_tick_volume = int((df["tick_volume"] == 0).sum())
    rep.real_volume_available = bool((df["real_volume"] > 0).any())
    sp = df["spread"]
    rep.spread_points = {"min": float(sp.min()), "median": float(sp.median()), "p95": float(sp.quantile(.95)),
                         "max": float(sp.max())}

    if tf == Timeframe.D1:
        return rep  # daily bars: closures dominate; session logic at day granularity is not meaningful
    step = tf.minutes * 60
    ep = np.sort(df["server_epoch"].to_numpy(dtype=np.int64))
    gaps = np.diff(ep)
    idx = np.nonzero(gaps > step)[0]
    if len(idx) == 0:
        rep.missing_bars = {"closed": 0, "missing": 0, "unknown": 0}
        return rep
    missing = np.concatenate([np.arange(ep[i] + step, ep[i + 1], step, dtype=np.int64) for i in idx])
    cls = classify_missing(missing, sessions_trade)
    rep.missing_bars = {k: int((cls == k).sum()) for k in ("closed", "missing", "unknown")}
    # contiguous runs of non-"closed" missing bars, for the person to inspect
    sel = missing[cls != "closed"]
    if len(sel):
        breaks = np.nonzero(np.diff(sel) != step)[0]
        starts = np.concatenate([[0], breaks + 1])
        ends = np.concatenate([breaks, [len(sel) - 1]])
        for s, e in list(zip(starts, ends))[:MAX_GAP_ROWS]:
            rep.missing_runs.append({
                "server_start": pd.Timestamp(int(sel[s]), unit="s").isoformat(),
                "server_end": pd.Timestamp(int(sel[e]), unit="s").isoformat(),
                "bars": int(e - s + 1), "class": str(cls[cls != "closed"][s])})
    return rep
