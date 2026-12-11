"""Regime labels, new strategy families, confluence grading, and the validation tools.
Price series here are generated fixtures for unit tests, not market data."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algotrade.backtesting.engine import BacktestConfig, CostModel
from algotrade.backtesting.validation import (expand_grid, leaderboard, monte_carlo, objective, volume_ab_test,
                                              walk_forward)
from algotrade.regime import classify_regime, session_of
from algotrade.strategies import REGISTRY
from algotrade.strategies.confluence import ConfluenceStrategy

from tests.unit.test_phase4 import GOLD, frame, random_walk


def noisy(n=6000, seed=2):
    df = random_walk(n, seed)
    df["tick_volume"] = np.random.default_rng(seed).integers(50, 400, n)
    return df


def test_sessions_by_utc_hour():
    t = pd.Series(pd.to_datetime(["2026-01-05 03:00", "2026-01-05 08:00", "2026-01-05 14:00",
                                  "2026-01-05 18:00", "2026-01-05 22:30"], utc=True))
    assert session_of(t).tolist() == ["asia", "london", "london_ny_overlap", "new_york", "late"]


def test_regime_is_causal_and_labels_trend():
    df = noisy(3000)
    full = classify_regime(df)
    cut = classify_regime(df.iloc[:2000].reset_index(drop=True))
    pd.testing.assert_frame_equal(full.iloc[:2000].reset_index(drop=True), cut)
    up = frame(np.linspace(100, 400, 600) + np.sin(np.arange(600)) * 0.3, rng=0.2)
    assert classify_regime(up)["trend_regime"].iloc[-1] == "trend_up"


def test_session_filter_only_keeps_allowed_sessions():
    df = noisy(4000)
    sig = REGISTRY["donchian_breakout"](sessions=("london",)).generate(df)
    hours = pd.to_datetime(df["time"][sig["signal"] != 0]).dt.hour
    assert len(hours) > 0 and hours.between(7, 12).all()


def test_session_breakout_only_after_asia_range_and_once_per_side_per_day():
    df = noisy(4000)
    sig = REGISTRY["session_breakout"]().generate(df)
    t = pd.to_datetime(df["time"])
    s = sig["signal"]
    assert t[s != 0].dt.hour.between(7, 10).all()
    per_day = s[s != 0].groupby([t[s != 0].dt.date, s[s != 0]]).size()
    assert (per_day == 1).all()


def test_confluence_volume_factor_and_veto():
    df = noisy(5000)
    g_with = ConfluenceStrategy(use_volume=True).grade_frame(df)
    g_without = ConfluenceStrategy(use_volume=False).grade_frame(df)
    assert "volume" in g_with and "volume" not in g_without
    assert (g_with["max_score"] == 6).all() and (g_without["max_score"] == 5).all()
    sig = ConfluenceStrategy(min_grade="A").generate(df)
    traded = g_with.loc[sig["signal"] != 0]
    assert len(traded) > 0
    assert not traded["vetoed"].any() and traded["grade"].isin(["A*", "A"]).all()
    # momentum veto: no long with RSI below 50
    assert (g_with.loc[(g_with["direction"] == 1) & g_with["vetoed"], "veto_reason"] != "").all()


def test_confluence_stricter_grade_trades_less():
    df = noisy(5000)
    n = {g: int((ConfluenceStrategy(min_grade=g).generate(df)["signal"] != 0).sum()) for g in ("A*", "A", "B", "C")}
    assert n["A*"] <= n["A"] <= n["B"] <= n["C"]


def test_expand_grid_and_objective():
    assert len(expand_grid({"a": [1, 2], "b": [3, 4, 5]})) == 6 and expand_grid({}) == [{}]
    assert objective({"total_trades": 5, "profit_factor": 3.0}, 30) == float("-inf")
    assert objective({"total_trades": 1000, "profit_factor": 1.5}, 30) > objective({"total_trades": 60, "profit_factor": 1.5}, 30)


def test_walk_forward_never_tests_inside_holdout():
    df = noisy(6000)
    r = walk_forward(df, REGISTRY["donchian_breakout"], GOLD, CostModel(), BacktestConfig(), holdout=0.3, folds=3,
                     min_trades=5)
    ho = pd.Timestamp(r["holdout_start"])
    assert len(r["steps"]) == 3
    for s in r["steps"]:
        assert pd.Timestamp(s["train"][1]) < pd.Timestamp(s["test"][0]) and pd.Timestamp(s["test"][1]) < ho
    if not r["walk_forward_trades"].empty:
        assert pd.to_datetime(r["walk_forward_trades"]["entry_time"]).max() < ho
    assert pd.to_datetime(r["holdout_trades"]["signal_time"]).min() >= ho
    assert r["final_params"] in expand_grid({"period": [20, 55, 100], "sl_atr": [1.5, 2.5]})


def test_monte_carlo_bounds_and_determinism():
    trades = pd.DataFrame({"net": [100.0] * 30})
    m = monte_carlo(trades, 10_000, n=200)
    assert m["prob_loss"] == 0 and m["max_drawdown_pct"]["p5"] == 0
    mixed = pd.DataFrame({"net": np.r_[np.full(20, 150.0), np.full(30, -100.0)]})
    assert monte_carlo(mixed, 10_000, n=300) == monte_carlo(mixed, 10_000, n=300)
    assert monte_carlo(trades.head(3), 10_000)["runs"] == 0


def test_volume_ab_test_shape():
    out = volume_ab_test(noisy(5000), GOLD, CostModel(), BacktestConfig())
    assert set(out) >= {"with_volume", "without_volume", "research_difference", "holdout_difference"}
    assert "research_net_series" not in out["with_volume"]


def test_leaderboard_verdicts_are_conservative():
    base = {"final_params": {}, "walk_forward_efficiency": 0.5, "params_stable": 1.0, "holdout_p_value": 0.001}
    rows = [
        dict(base, symbol="X", strategy="good", holdout={"total_trades": 300, "profit_factor": 1.3},
             walk_forward_oos={"trades": 300, "profit_factor": 1.2}, stress_holdout_pf=1.1),
        dict(base, symbol="X", strategy="few", holdout={"total_trades": 10, "profit_factor": 3.0},
             walk_forward_oos={"trades": 20, "profit_factor": 2.0}, stress_holdout_pf=2.0),
        dict(base, symbol="X", strategy="fragile", holdout={"total_trades": 300, "profit_factor": 1.3},
             walk_forward_oos={"trades": 300, "profit_factor": 1.2}, stress_holdout_pf=0.95),
    ]
    v = {b["strategy"]: b["verdict"] for b in leaderboard(rows)}
    assert v == {"good": "candidate for shadow trading", "few": "insufficient trades", "fragile": "weak / inconclusive"}


def test_leaderboard_needs_significance_after_multiple_testing():
    row = {"final_params": {}, "walk_forward_efficiency": 0.5, "params_stable": 1.0, "symbol": "X",
           "holdout": {"total_trades": 300, "profit_factor": 1.3}, "walk_forward_oos": {"trades": 300, "profit_factor": 1.2},
           "stress_holdout_pf": 1.1}
    rows = [dict(row, strategy=f"s{i}", holdout_p_value=0.02) for i in range(10)]
    assert {b["verdict"] for b in leaderboard(rows)} == {"weak / inconclusive"}  # 0.02 > 0.05 / 10


def test_bootstrap_p_value():
    from algotrade.backtesting.validation import bootstrap_p_value
    assert bootstrap_p_value(np.full(50, 10.0)) == 0.0
    assert bootstrap_p_value(np.full(50, -10.0)) == 1.0
    assert bootstrap_p_value(np.ones(3)) is None
