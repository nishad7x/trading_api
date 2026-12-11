"""Robustness tests: walk-forward, Monte Carlo, breakdowns, and the hold-out leaderboard.

Data discipline
    The series is split once: the first (1 - holdout) is the RESEARCH period, the rest is the
    HOLD-OUT. Walk-forward only ever sees the research period. The hold-out is evaluated exactly
    once per strategy, with the parameters chosen on the full research period, and is never used
    to pick parameters or to rank variants inside a strategy.
Walk-forward (rolling, anchored=False)
    The research period is cut into ``folds`` + ``train_folds`` equal blocks. For each step k, the
    grid is evaluated on blocks [k, k + train_folds) and the best parameter set (by the objective,
    with a minimum trade count) is run on block k + train_folds. Out-of-sample blocks are
    concatenated. Walk-forward efficiency = OOS objective / mean in-sample objective of the chosen sets.
Monte Carlo
    Trade P&L sequence bootstrapped (resampled with replacement) ``n`` times on the starting equity.
    Reports the distribution of final return and max drawdown, and P(drawdown worse than a limit).
    This measures sequence/luck risk of the SAME trades; it cannot create edge that is not there.
"""
from __future__ import annotations

import itertools
from typing import Any, Optional

import numpy as np
import pandas as pd

from ..regime import classify_regime
from .engine import BacktestConfig, CostModel, InstrumentSpec, run_backtest
from .metrics import compute_metrics

# Small, pre-declared grids. Kept deliberately coarse so that walk-forward tests a handful of
# hypotheses per strategy rather than mining thousands of variants.
PARAM_GRIDS: dict[str, dict[str, list[Any]]] = {
    "ema_crossover": {"fast": [10, 20, 50], "slow": [50, 100, 200]},
    "adx_trend": {"threshold": [20.0, 25.0, 30.0], "sl_atr": [1.5, 2.5]},
    "supertrend": {"period": [10, 20], "mult": [2.0, 3.0, 4.0]},
    "donchian_breakout": {"period": [20, 55, 100], "sl_atr": [1.5, 2.5]},
    "rsi_reversal": {"low": [20.0, 30.0], "tp_rr": [1.0, 1.5]},
    "bollinger_reversion": {"k": [2.0, 2.5, 3.0], "tp_rr": [1.0, 1.5]},
    "zscore_reversion": {"entry": [2.0, 2.5, 3.0], "period": [50, 100]},
    "smc_structure_break": {"swing": [3, 5, 8], "only_choch": [False, True]},
    "session_breakout": {"sl_atr": [1.0, 1.5, 2.5], "tp_rr": [1.5, 2.0, 3.0]},
    "vwap_reversion": {"k": [1.5, 2.0, 3.0], "tp_rr": [1.0, 1.5]},
    "volatility_squeeze": {"squeeze_pct": [0.1, 0.2, 0.3], "channel": [20, 40]},
    "confluence": {"min_grade": ["A*", "A", "B"], "tp_rr": [1.5, 2.0, 3.0]},
}


def expand_grid(grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    if not grid:
        return [{}]
    keys = list(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]


def objective(m: dict[str, Any], min_trades: int) -> float:
    """Expectancy per trade in R-ish units is not available on all metrics, so use profit factor,
    shrunk towards 1 for small samples. Below ``min_trades`` a variant is not eligible (-inf)."""
    n = m.get("total_trades", 0)
    pf = m.get("profit_factor")
    if n < min_trades or pf is None:
        return float("-inf")
    return 1 + (pf - 1) * n / (n + 50)


def _run(bars: pd.DataFrame, signals: pd.DataFrame, a: int, b: int, spec: InstrumentSpec, costs: CostModel,
         cfg: BacktestConfig):
    r = run_backtest(bars.iloc[a:b].reset_index(drop=True), signals.iloc[a:b].reset_index(drop=True), spec, costs, cfg)
    return r, compute_metrics(r.trades, r.equity, cfg.initial_equity)


def walk_forward(bars: pd.DataFrame, strategy_cls, spec: InstrumentSpec, costs: CostModel, cfg: BacktestConfig,  # type: ignore[no-untyped-def]
                 grid: Optional[dict[str, list[Any]]] = None, holdout: float = 0.3, folds: int = 4,
                 train_folds: int = 2, min_trades: int = 30) -> dict[str, Any]:
    grid = PARAM_GRIDS.get(strategy_cls.name, {}) if grid is None else grid
    combos = expand_grid(grid)
    research_end = int(len(bars) * (1 - holdout))
    edges = np.linspace(0, research_end, folds + train_folds + 1).astype(int)
    # signals are causal, so computing them once on the full series equals computing them bar by bar
    sigs = {i: strategy_cls(**p).generate(bars) for i, p in enumerate(combos)}
    steps, oos_trades = [], []
    for k in range(folds):
        a, m, b = edges[k], edges[k + train_folds], edges[k + train_folds + 1]
        scored = [(objective(_run(bars, sigs[i], a, m, spec, costs, cfg)[1], min_trades), i) for i in sigs]
        best_score, best = max(scored)
        r, met = _run(bars, sigs[best], m, b, spec, costs, cfg)
        steps.append({"train": [str(bars["time"].iat[a]), str(bars["time"].iat[m - 1])],
                      "test": [str(bars["time"].iat[m]), str(bars["time"].iat[b - 1])],
                      "params": combos[best], "train_objective": None if np.isinf(best_score) else round(best_score, 3),
                      "test_trades": met.get("total_trades", 0), "test_pf": met.get("profit_factor"),
                      "test_net": met.get("net_profit", 0.0), "test_dd_pct": met.get("max_drawdown_pct", 0.0)})
        oos_trades.append(r.trades)
    oos = pd.concat([t for t in oos_trades if not t.empty], ignore_index=True) if any(
        not t.empty for t in oos_trades) else pd.DataFrame()
    oos_m = trade_metrics(oos)
    ins = [s["train_objective"] for s in steps if s["train_objective"] is not None]
    oos_obj = objective({"total_trades": oos_m["trades"], "profit_factor": oos_m["profit_factor"]}, 1)
    eff = round((oos_obj - 1) / (np.mean(ins) - 1), 2) if ins and np.mean(ins) > 1 and np.isfinite(oos_obj) else None
    # final parameters for the hold-out: best on the whole research period
    full = [(objective(_run(bars, sigs[i], 0, research_end, spec, costs, cfg)[1], min_trades), i) for i in sigs]
    _, final = max(full)
    hr, hm = _run(bars, sigs[final], research_end, len(bars), spec, costs, cfg)
    return {"strategy": strategy_cls.name, "family": strategy_cls.family, "grid_size": len(combos), "steps": steps,
            "walk_forward_oos": oos_m, "walk_forward_efficiency": eff, "params_stable": _stability(steps),
            "final_params": combos[final], "holdout_start": str(bars["time"].iat[research_end]),
            "holdout": hm, "holdout_trades": hr.trades, "walk_forward_trades": oos}


def _stability(steps: list[dict[str, Any]]) -> float:
    """Share of walk-forward steps that picked the most common parameter set (1.0 = always the same)."""
    keys = [repr(sorted(s["params"].items())) for s in steps]
    return round(max(keys.count(k) for k in keys) / len(keys), 2) if keys else 0.0


def trade_metrics(trades: pd.DataFrame) -> dict[str, Any]:
    if trades is None or trades.empty:
        return {"trades": 0, "profit_factor": None, "net": 0.0, "win_rate_pct": None, "expectancy": None}
    net = trades["net"].to_numpy(float)
    gp, gl = net[net > 0].sum(), -net[net <= 0].sum()
    return {"trades": int(len(net)), "profit_factor": round(float(gp / gl), 2) if gl > 0 else None,
            "net": round(float(net.sum()), 2), "win_rate_pct": round(100 * float((net > 0).mean()), 1),
            "expectancy": round(float(net.mean()), 2)}


def monte_carlo(trades: pd.DataFrame, initial_equity: float, n: int = 2000, dd_limit_pct: float = 10.0,
                seed: int = 7) -> dict[str, Any]:
    """Bootstrap the per-trade return (net / equity before the trade) and compound it."""
    if trades is None or len(trades) < 10:
        return {"runs": 0, "note": "fewer than 10 trades: Monte Carlo not meaningful"}
    net = trades["net"].to_numpy(float)
    eq_before = initial_equity + np.r_[0, np.cumsum(net)[:-1]]
    rets = net / np.where(eq_before > 0, eq_before, np.nan)
    rets = rets[np.isfinite(rets)]
    rng = np.random.default_rng(seed)
    sample = rng.choice(rets, size=(n, len(rets)), replace=True)
    paths = np.cumprod(1 + sample, axis=1)
    final = 100 * (paths[:, -1] - 1)
    peak = np.maximum.accumulate(np.c_[np.ones(n), paths], axis=1)[:, 1:]
    mdd = 100 * (paths / peak - 1).min(axis=1)
    q = lambda x, p: round(float(np.percentile(x, p)), 2)  # noqa: E731
    return {"runs": n, "trades_per_run": int(len(rets)),
            "final_return_pct": {"p5": q(final, 5), "p50": q(final, 50), "p95": q(final, 95)},
            "max_drawdown_pct": {"p5": q(mdd, 5), "p50": q(mdd, 50), "p95": q(mdd, 95)},
            "prob_loss": round(float((final < 0).mean()), 3),
            f"prob_drawdown_worse_than_{dd_limit_pct:g}pct": round(float((mdd < -dd_limit_pct).mean()), 3)}


def breakdown(trades: pd.DataFrame, bars: pd.DataFrame, regime: Optional[pd.DataFrame] = None) -> dict[str, Any]:
    """Trade results by session, trend regime, volatility regime, direction, and weekday,
    labelled with the regime known at the SIGNAL bar."""
    if trades is None or trades.empty:
        return {}
    regime = classify_regime(bars) if regime is None else regime
    lab = regime.set_axis(pd.DatetimeIndex(pd.to_datetime(bars["time"])))
    t = trades.copy()
    st = pd.DatetimeIndex(pd.to_datetime(t["signal_time"]))
    for col in ("session", "trend_regime", "vol_regime"):
        t[col] = lab[col].reindex(st).to_numpy()
    t["direction"] = np.where(t["direction"] == 1, "long", "short")
    t["weekday"] = st.day_name().to_numpy()
    return {col: {str(k): trade_metrics(g) for k, g in t.groupby(col)}
            for col in ("session", "trend_regime", "vol_regime", "direction", "weekday")}


def volume_ab_test(bars: pd.DataFrame, spec: InstrumentSpec, costs: CostModel, cfg: BacktestConfig,
                   holdout: float = 0.3, min_grade: str = "A", **kw: Any) -> dict[str, Any]:
    """Confluence with vs without the tick-volume factor/veto, same everything else.
    Reported on the research period and the hold-out separately, plus a bootstrap p-value
    style check of whether the difference in mean trade result is distinguishable from noise."""
    from ..strategies.confluence import ConfluenceStrategy
    split = int(len(bars) * (1 - holdout))
    out: dict[str, Any] = {"min_grade": min_grade}
    for label, use in (("with_volume", True), ("without_volume", False)):
        sig = ConfluenceStrategy(use_volume=use, min_grade=min_grade, **kw).generate(bars)
        res = {}
        for part, (a, b) in (("research", (0, split)), ("holdout", (split, len(bars)))):
            r, _ = _run(bars, sig, a, b, spec, costs, cfg)
            res[part] = trade_metrics(r.trades)
            res[f"{part}_net_series"] = r.trades["net"].to_numpy(float) if not r.trades.empty else np.array([])
        out[label] = res
    for part in ("research", "holdout"):
        a, b = out["with_volume"].pop(f"{part}_net_series"), out["without_volume"].pop(f"{part}_net_series")
        out[f"{part}_difference"] = _mean_diff_test(a, b)
    return out


def _mean_diff_test(a: np.ndarray, b: np.ndarray, n: int = 5000, seed: int = 11) -> dict[str, Any]:
    if len(a) < 10 or len(b) < 10:
        return {"note": "too few trades to compare"}
    rng = np.random.default_rng(seed)
    diff = a.mean() - b.mean()
    boots = rng.choice(a, (n, len(a))).mean(1) - rng.choice(b, (n, len(b))).mean(1)
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return {"mean_trade_with_minus_without": round(float(diff), 2), "ci95": [round(float(lo), 2), round(float(hi), 2)],
            "distinguishable_from_zero": bool(lo > 0 or hi < 0)}


def bootstrap_p_value(net: np.ndarray, n: int = 5000, seed: int = 5) -> Optional[float]:
    """One-sided bootstrap p-value for 'mean trade result > 0' (share of resampled means <= 0)."""
    net = np.asarray(net, float)
    if len(net) < 10:
        return None
    means = np.random.default_rng(seed).choice(net, (n, len(net))).mean(1)
    return round(float((means <= 0).mean()), 4)


def leaderboard(rows: list[dict[str, Any]], min_holdout_trades: int = 100, alpha: float = 0.05) -> list[dict[str, Any]]:
    """Rank by HOLD-OUT profit factor, after the hold-out was evaluated once per strategy.

    Verdicts are rule-based and deliberately strict, because many variants are tested at once:
    "candidate for shadow trading" needs >= ``min_holdout_trades`` hold-out trades, hold-out PF >= 1.2,
    walk-forward out-of-sample PF >= 1.1, stressed-cost hold-out PF >= 1.05, AND a hold-out
    bootstrap p-value below alpha / (number of strategy x symbol rows tested) (Bonferroni).
    See test_leaderboard_needs_significance_after_multiple_testing.
    """
    k = max(len(rows), 1)
    board = []
    for r in rows:
        h, w = r["holdout"], r["walk_forward_oos"]
        n, pf, wpf = h.get("total_trades", 0), h.get("profit_factor"), w.get("profit_factor")
        ht = r.get("holdout_trades")
        p = r.get("holdout_p_value")
        if p is None and isinstance(ht, pd.DataFrame) and not ht.empty:
            p = bootstrap_p_value(ht["net"].to_numpy(float))
        if n < min_holdout_trades or pf is None:
            verdict = "insufficient trades"
        elif (pf >= 1.2 and (wpf or 0) >= 1.1 and (r.get("stress_holdout_pf") or 0) >= 1.05
              and p is not None and p <= alpha / k):
            verdict = "candidate for shadow trading"
        elif pf > 1.0 and (wpf or 0) > 1.0:
            verdict = "weak / inconclusive"
        else:
            verdict = "no edge"
        board.append({"symbol": r.get("symbol"), "strategy": r["strategy"], "params": r["final_params"],
                      "wf_oos_trades": w["trades"], "wf_oos_pf": wpf, "wf_efficiency": r["walk_forward_efficiency"],
                      "params_stable": r["params_stable"], "holdout_trades": n, "holdout_pf": pf,
                      "holdout_net": h.get("net_profit"), "holdout_dd_pct": h.get("max_drawdown_pct"),
                      "holdout_p_value": p, "p_threshold": round(alpha / k, 5),
                      "stress_holdout_pf": r.get("stress_holdout_pf"),
                      "mc_prob_dd_gt_10pct": (r.get("monte_carlo") or {}).get("prob_drawdown_worse_than_10pct"),
                      "verdict": verdict})
    return sorted(board, key=lambda x: (x["holdout_pf"] is not None, x["holdout_pf"] or 0), reverse=True)


__all__ = ["PARAM_GRIDS", "breakdown", "expand_grid", "bootstrap_p_value", "leaderboard", "monte_carlo", "objective", "trade_metrics",
           "volume_ab_test", "walk_forward"]
