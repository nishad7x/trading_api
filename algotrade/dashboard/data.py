"""File loaders for the dashboard. Pure functions over the platform's own outputs, so they are
testable without Streamlit and can never place or change anything."""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from ..risk import RiskStateStore, load_limits


def read_jsonl(path: str | Path, limit: Optional[int] = None) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        return pd.DataFrame()
    lines = p.read_text().splitlines()
    if limit:
        lines = lines[-limit:]
    rows = []
    for ln in lines:
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:  # a partially written last line while the runner appends
            continue
    return pd.DataFrame(rows)


def runner_status(log_dir: str = "logs/shadow") -> dict[str, Any]:
    pid_file = Path(log_dir) / "runner.pid"
    if not pid_file.exists():
        return {"running": False, "pid": None, "note": "no runner.pid (scripts/run_shadow.sh not started)"}
    try:
        pid = int(pid_file.read_text().strip())
    except ValueError:
        return {"running": False, "pid": None, "note": "unreadable runner.pid"}
    try:
        os.kill(pid, 0)  # signal 0: existence check only
        alive = True
    except ProcessLookupError:
        alive = False
    except PermissionError:
        alive = True
    return {"running": alive, "pid": pid, "note": "" if alive else "pid file present but process not running"}


def risk_overview(state_dir: str, limits_path: str = "config/risk.yaml") -> dict[str, Any]:
    store = RiskStateStore(state_dir)
    st = store.load()
    return {"limits": asdict(load_limits(limits_path)), "state": asdict(st),
            "kill_file": store.kill_file_reason()}


def signals(log_dir: str = "logs/shadow", limit: int = 2000) -> pd.DataFrame:
    df = read_jsonl(Path(log_dir) / "signals.jsonl", limit)
    if df.empty:
        return df
    intent = pd.json_normalize(df["intent"]).add_prefix("intent.") if "intent" in df else pd.DataFrame()
    out = pd.concat([df.drop(columns=["intent"], errors="ignore"), intent], axis=1)
    out["direction"] = out.get("intent.direction", pd.Series(dtype=float)).map({1: "buy", -1: "sell"})
    return out


def paper_trades(log_dir: str = "logs/shadow") -> pd.DataFrame:
    df = read_jsonl(Path(log_dir) / "trades.jsonl")
    if df.empty:
        return df
    df["exit_time"] = pd.to_datetime(df["exit_time"], utc=True)
    df = df.sort_values("exit_time")
    df["cum_net"] = df["net"].astype(float).cumsum()
    return df


def decisions(log_dir: str = "logs/shadow", limit: int = 500) -> pd.DataFrame:
    df = read_jsonl(Path(log_dir) / "decisions.jsonl", limit)
    if df.empty:
        return df
    df["failures"] = df["decision"].map(lambda d: "; ".join(d.get("failures", [])) if isinstance(d, dict) else "")
    df["symbol"] = df["intent"].map(lambda i: i.get("symbol") if isinstance(i, dict) else None)
    df["strategy"] = df["intent"].map(lambda i: i.get("strategy") if isinstance(i, dict) else None)
    return df[["time", "mode", "symbol", "strategy", "status", "note", "failures"]]


def checks_of(decision_row: dict[str, Any]) -> pd.DataFrame:
    d = decision_row.get("decision") or {}
    return pd.DataFrame(d.get("checks", []))


def research(path: str = "reports/research_M15.json") -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def leaderboard(report: dict[str, Any]) -> pd.DataFrame:
    return pd.DataFrame(report.get("leaderboard", []))


def volume_ab(report: dict[str, Any]) -> pd.DataFrame:
    rows = []
    for sym, by_grade in (report.get("volume_ab") or {}).items():
        for grade, r in by_grade.items():
            for part in ("research", "holdout"):
                rows.append({"symbol": sym, "min_grade": grade, "period": part,
                             "with_trades": r["with_volume"][part]["trades"],
                             "with_pf": r["with_volume"][part]["profit_factor"],
                             "without_trades": r["without_volume"][part]["trades"],
                             "without_pf": r["without_volume"][part]["profit_factor"],
                             "diff_ci95": (r.get(f"{part}_difference") or {}).get("ci95")})
    return pd.DataFrame(rows)


def data_quality(path: str = "reports/data_quality.json") -> pd.DataFrame:
    """One row per symbol x timeframe from ``cli data-report``'s JSON."""
    p = Path(path)
    if not p.exists():
        return pd.DataFrame()
    raw = json.loads(p.read_text())
    rows = []
    for canonical, entry in (raw.get("symbols") or {}).items():
        for tf, rep in (entry.get("timeframes") or {}).items():
            mb = rep.get("missing_bars") or {}
            sp = rep.get("spread_points") or {}
            rows.append({"symbol": canonical, "timeframe": tf, "bars": rep.get("bars"), "first": rep.get("first"),
                         "last": rep.get("last"), "duplicates": rep.get("duplicates"),
                         "ohlc_violations": rep.get("ohlc_violations"), "closed": mb.get("closed"),
                         "in_session_missing": mb.get("missing"), "spread_median": sp.get("median"),
                         "spread_p95": sp.get("p95"), "real_volume": rep.get("real_volume_available")})
    return pd.DataFrame(rows)
