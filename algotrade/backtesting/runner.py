"""Run registered strategies on stored broker bars with a chronological in-sample / hold-out split.

The hold-out (last ``holdout`` fraction) is only REPORTED here. Nothing is tuned on it, and
parameter search (Phase 4b: walk-forward / Optuna) must never see it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from ..connectors.models import SymbolSpec
from .engine import BacktestConfig, CostModel, InstrumentSpec, run_backtest
from .metrics import compute_metrics


def save_spec(data_dir: str, spec: SymbolSpec) -> Path:
    p = Path(data_dir) / "specs" / f"{spec.name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(spec.model_dump_json(indent=2))
    return p


def load_spec(data_dir: str, symbol: str) -> SymbolSpec:
    p = Path(data_dir) / "specs" / f"{symbol}.json"
    if not p.exists():
        raise FileNotFoundError(f"{p} missing: run `python -m algotrade.cli collect` once with MT5 attached")
    return SymbolSpec.model_validate_json(p.read_text())


def cost_model_from_spec(spec: SymbolSpec, commission_per_lot_side: float = 0.0, slippage_points: float = 0.0,
                         spread_mult: float = 1.0) -> tuple[CostModel, list[str]]:
    notes = []
    sl, ss = spec.swap_per_lot_per_night()
    if sl is None:
        notes.append(f"swap mode {spec.swap_mode} not converted: swaps NOT charged in this run")
        sl = ss = 0.0
    return CostModel(commission_per_lot_side=commission_per_lot_side, slippage_points=slippage_points,
                     spread_mult=spread_mult, swap_long_per_lot=sl, swap_short_per_lot=ss,
                     swap_triple_weekday=(spec.swap_rollover3days - 1) % 7), notes


def run_split(bars: pd.DataFrame, strategy, spec: SymbolSpec, costs: CostModel, cfg: BacktestConfig,  # type: ignore[no-untyped-def]
              holdout: float = 0.3) -> dict[str, Any]:
    signals = strategy.generate(bars)  # computed once on the full series; causal by construction
    split = int(len(bars) * (1 - holdout))
    ins = InstrumentSpec.from_symbol_spec(spec)
    out: dict[str, Any] = {"strategy": strategy.name, "family": strategy.family, "params": strategy.params(),
                           "split_time": str(bars["time"].iat[split])}
    for label, sl in (("in_sample", slice(0, split)), ("holdout", slice(split, len(bars)))):
        b, s = bars.iloc[sl].reset_index(drop=True), signals.iloc[sl].reset_index(drop=True)
        r = run_backtest(b, s, ins, costs, cfg)
        out[label] = compute_metrics(r.trades, r.equity, cfg.initial_equity)
        out[label]["rejected_signals"] = int(len(r.rejections))
        out[f"{label}_trades"] = r.trades
    return out


def write_report(results: list[dict[str, Any]], path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    clean = [{k: v for k, v in r.items() if not k.endswith("_trades")} for r in results]
    Path(path).write_text(json.dumps(clean, indent=2, default=str))
