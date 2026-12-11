"""Parquet storage, partitioned by symbol / timeframe / year, queried through DuckDB.

Layout::

    <data_dir>/bars/symbol=XAUUSD/tf=M15/year=2026.parquet

Columns: time (UTC, tz-aware), server_epoch (raw broker time), open, high, low, close,
tick_volume (count of price changes, NOT traded volume), real_volume (exchange volume,
usually 0 for CFDs), spread (points, as recorded by the broker for the bar).

Only *completed* bars are stored. The forming bar changes until it closes, so it is always
read live (see ``collector.latest_bars``). Writes are idempotent: re-writing a bar replaces
it, so incremental runs never create duplicates.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Iterable

import pandas as pd

from ..connectors.models import Bar, Timeframe

COLUMNS = ["time", "server_epoch", "open", "high", "low", "close", "tick_volume", "real_volume", "spread"]
DTYPES = {"server_epoch": "int64", "open": "float64", "high": "float64", "low": "float64", "close": "float64",
          "tick_volume": "int64", "real_volume": "int64", "spread": "int32"}


def bars_to_frame(bars: Iterable[Bar]) -> pd.DataFrame:
    df = pd.DataFrame([b.model_dump() for b in bars], columns=COLUMNS)
    if df.empty:
        return df.astype(DTYPES).assign(time=pd.to_datetime(df["time"], utc=True))
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.astype(DTYPES)


class BarStore:
    def __init__(self, data_dir: str | os.PathLike[str]):
        self.root = Path(data_dir) / "bars"

    def _dir(self, symbol: str, tf: Timeframe) -> Path:
        return self.root / f"symbol={symbol}" / f"tf={tf.value}"

    def write(self, symbol: str, tf: Timeframe, df: pd.DataFrame) -> int:
        """Upsert bars (dedup on time, newest write wins). Returns rows written in this call."""
        if df.empty:
            return 0
        df = df[COLUMNS].copy()
        d = self._dir(symbol, tf)
        d.mkdir(parents=True, exist_ok=True)
        for year, part in df.groupby(df["time"].dt.year):
            path = d / f"year={year}.parquet"
            if path.exists():
                part = pd.concat([pd.read_parquet(path), part], ignore_index=True)
            part = (part.drop_duplicates("time", keep="last").sort_values("time").reset_index(drop=True))
            _atomic_parquet(part, path)
        return len(df)

    def read(self, symbol: str, tf: Timeframe, start: pd.Timestamp | None = None,
             end: pd.Timestamp | None = None) -> pd.DataFrame:
        d = self._dir(symbol, tf)
        files = sorted(d.glob("year=*.parquet")) if d.exists() else []
        if not files:
            return bars_to_frame([])
        df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True).sort_values("time")
        if start is not None:
            df = df[df["time"] >= start]
        if end is not None:
            df = df[df["time"] < end]
        return df.reset_index(drop=True)

    def last_time(self, symbol: str, tf: Timeframe) -> pd.Timestamp | None:
        d = self._dir(symbol, tf)
        files = sorted(d.glob("year=*.parquet"), key=lambda p: int(p.stem.split("=")[1])) if d.exists() else []
        if not files:
            return None
        t = pd.read_parquet(files[-1], columns=["time"])["time"]
        return None if t.empty else t.max()

    def series(self) -> list[tuple[str, Timeframe]]:
        out = []
        for sd in sorted(self.root.glob("symbol=*")):
            for td in sorted(sd.glob("tf=*")):
                out.append((sd.name.split("=", 1)[1], Timeframe(td.name.split("=", 1)[1])))
        return out

    def renormalize(self, symbol: str, tf: Timeframe, to_utc) -> int:  # type: ignore[no-untyped-def]
        """Recompute UTC ``time`` from the raw ``server_epoch`` with a (new) broker clock rule."""
        df = self.read(symbol, tf)
        if df.empty:
            return 0
        df["time"] = pd.to_datetime([to_utc(int(e)) for e in df["server_epoch"]], utc=True)
        for f in self._dir(symbol, tf).glob("year=*.parquet"):
            f.unlink()
        self.write(symbol, tf, df)
        return len(df)

    def duckdb(self):  # type: ignore[no-untyped-def]
        """DuckDB connection with a ``bars`` view over every stored partition."""
        import duckdb

        con = duckdb.connect()
        pattern = str(self.root / "symbol=*" / "tf=*" / "year=*.parquet")
        if list(self.root.glob("symbol=*/tf=*/year=*.parquet")):
            con.execute(f"CREATE VIEW bars AS SELECT * FROM read_parquet('{pattern}', hive_partitioning=true)")
        return con


def _atomic_parquet(df: pd.DataFrame, path: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
