"""Performance metrics. Computed from realised trades and the bar-level equity curve."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


def _streak(x: np.ndarray, val: bool) -> int:
    best = cur = 0
    for v in x:
        cur = cur + 1 if v == val else 0
        best = max(best, cur)
    return best


def compute_metrics(trades: pd.DataFrame, equity: pd.Series, initial_equity: float) -> dict[str, Any]:
    m: dict[str, Any] = {"total_trades": int(len(trades))}
    eq = equity.dropna()
    if eq.empty:
        return m
    dd = eq / eq.cummax() - 1
    m["max_drawdown_pct"] = round(100 * float(dd.min()), 2)
    m["net_profit"] = round(float(eq.iloc[-1] - initial_equity), 2)
    m["return_on_capital_pct"] = round(100 * (float(eq.iloc[-1]) / initial_equity - 1), 2)
    daily = eq.resample("1D").last().dropna().pct_change().dropna()
    if len(daily) > 5 and daily.std() > 0:
        m["sharpe_daily_ann"] = round(float(daily.mean() / daily.std() * math.sqrt(252)), 2)
        neg = daily[daily < 0]
        m["sortino_daily_ann"] = round(float(daily.mean() / neg.std() * math.sqrt(252)), 2) if len(neg) > 1 else None
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    if eq.iloc[-1] > 0 and years >= 0.5:
        cagr = (float(eq.iloc[-1]) / initial_equity) ** (1 / years) - 1
        m["annualized_return_pct"] = round(100 * cagr, 2)
        m["calmar"] = round(cagr / abs(dd.min()), 2) if dd.min() < 0 else None
    m["monthly_returns_pct"] = {str(k.date()): round(100 * float(v), 2)
                                for k, v in eq.resample("ME").last().pct_change().dropna().items()}
    if trades.empty:
        return m
    net = trades["net"].to_numpy(float)
    wins, losses = net[net > 0], net[net <= 0]
    gp, gl = float(wins.sum()), float(-losses.sum())
    m.update({
        "winning_trades": int(len(wins)), "losing_trades": int(len(losses)),
        "win_rate_pct": round(100 * len(wins) / len(net), 1),
        "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
        "profit_factor": round(gp / gl, 2) if gl > 0 else None,
        "expected_value_per_trade": round(float(net.mean()), 2),
        "avg_win": round(float(wins.mean()), 2) if len(wins) else None,
        "avg_loss": round(float(losses.mean()), 2) if len(losses) else None,
        "max_consecutive_wins": _streak(net > 0, True), "max_consecutive_losses": _streak(net > 0, False),
        "trading_costs": round(float(trades["commission"].sum() + trades["swap"].sum() + trades["spread_cost"].sum()), 2),
        "avg_bars_in_trade": round(float(trades["bars"].mean()), 1),
    })
    m["payoff_ratio"] = round(m["avg_win"] / abs(m["avg_loss"]), 2) if m.get("avg_win") and m.get("avg_loss") else None
    m["recovery_factor"] = round(m["net_profit"] / (abs(m["max_drawdown_pct"]) / 100 * initial_equity), 2) \
        if m["max_drawdown_pct"] < 0 else None
    span = (equity.index[-1] - equity.index[0]).total_seconds()
    held = (pd.to_datetime(trades["exit_time"]) - pd.to_datetime(trades["entry_time"])).dt.total_seconds().sum()
    m["exposure_pct"] = round(100 * held / span, 1) if span > 0 else None
    return m
