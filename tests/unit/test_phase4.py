"""Indicators, SMC definitions, look-ahead safety, and backtester fill rules.
Price series here are generated fixtures for unit tests, not market data."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algotrade.backtesting.engine import BacktestConfig, CostModel, InstrumentSpec, position_size, run_backtest
from algotrade.backtesting.metrics import compute_metrics
from algotrade.indicators import atr, bollinger, donchian, ema, rsi, supertrend
from algotrade.market_structure import SMCConfig, fair_value_gaps, liquidity_sweeps, market_structure, swings
from algotrade.strategies import REGISTRY

GOLD = InstrumentSpec("XAUUSD", point=0.01, tick_size=0.01, tick_value=1.0, volume_min=0.01, volume_max=100,
                      volume_step=0.01, stops_level_points=0, digits=2)


def frame(closes, spread=0, rng=0.5, opens=None):
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]] if opens is None else np.asarray(opens, float)
    t = pd.date_range("2026-01-05", periods=len(c), freq="15min", tz="UTC")
    return pd.DataFrame({"time": t, "open": o, "high": np.maximum(o, c) + rng, "low": np.minimum(o, c) - rng,
                         "close": c, "tick_volume": 100, "spread": spread, "real_volume": 0,
                         "server_epoch": (t.view("int64") // 10**9) + 7200})


def random_walk(n=3000, seed=1):
    r = np.random.default_rng(seed)
    return frame(2000 + np.cumsum(r.normal(0, 1.5, n)), spread=20, rng=1.0)


# ------------------------------------------------------------------ indicators
def test_rsi_extremes_and_range():
    up = frame(np.arange(100, 160))
    assert rsi(up["close"]).iloc[-1] == 100
    r = rsi(random_walk()["close"]).dropna()
    assert r.between(0, 100).all()


def test_atr_constant_range():
    df = frame(np.full(50, 100.0), rng=1.0)
    assert atr(df, 14).iloc[-1] == pytest.approx(2.0)


def test_ema_sma_warmup_is_nan_not_backfilled():
    s = random_walk()["close"]
    assert ema(s, 20).iloc[:19].isna().all() and bollinger(s, 20)["mid"].iloc[:19].isna().all()


def test_donchian_excludes_current_bar():
    df = frame([1, 2, 3, 4, 10])
    assert donchian(df, 3)["upper"].iloc[-1] == pytest.approx(4 + 0.5)


def test_supertrend_flips_on_trend_change():
    df = frame(np.r_[np.linspace(100, 150, 80), np.linspace(150, 90, 80)], rng=0.3)
    d = supertrend(df, 10, 3)["direction"]
    assert d.iloc[70] == 1 and d.iloc[-1] == -1


# ------------------------------------------------------------------ SMC
def zigzag():
    # up-leg to 110, pullback to 104, break above 110 (BOS), drop below 104 swing low (CHoCH)
    path = [100, 102, 104, 106, 108, 110, 108, 106, 104, 106, 108, 109, 111, 113, 112, 110, 107, 105, 103, 101, 100]
    return frame(path, rng=0.2)


def test_swings_reported_only_after_confirmation():
    df = zigzag()
    sw = swings(df, SMCConfig(swing_left=2, swing_right=2))
    i = int(np.nanargmax(sw["swing_high"].to_numpy() == 110.2))
    assert sw["swing_high_idx"].iat[i] == 5 and i == 7  # pivot bar 5, known at bar 7


def test_bos_then_choch():
    ms = market_structure(zigzag(), SMCConfig(swing_left=2, swing_right=2))
    ev = ms[ms["event"] != 0]
    assert list(ev["kind"]) == ["BOS", "CHoCH"] and list(ev["event"]) == [1, -1]
    assert ev["level"].iloc[0] == pytest.approx(110.2) and ev["level"].iloc[1] == pytest.approx(103.8)


def test_fvg_definition():
    df = frame([100, 101, 105, 106], rng=0.2)
    df.loc[2, ["open", "high", "low", "close"]] = [101.5, 106, 101.4, 105.8]
    df.loc[3, ["open", "high", "low", "close"]] = [105.8, 107, 104, 106.5]
    f = fair_value_gaps(df, SMCConfig(fvg_min_atr=0.0))
    assert f["fvg"].iat[3] == 1 and f["fvg_bottom"].iat[3] == pytest.approx(df["high"].iat[1])
    assert f["fvg_top"].iat[3] == pytest.approx(104)


def test_liquidity_sweep_uses_prior_swing():
    df = zigzag()
    cfg = SMCConfig(swing_left=2, swing_right=2)
    ms = market_structure(df, cfg)
    df.loc[8, ["high", "close"]] = [111.0, 104.0]  # wick above the 110.2 swing high, close back below
    sw = liquidity_sweeps(df, ms, cfg)
    assert sw.iat[8] == -1


# ------------------------------------------------------------------ look-ahead safety
@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_strategy_has_no_lookahead(name):
    df = random_walk(1500, seed=3)
    strat = REGISTRY[name]()
    full = strat.generate(df)
    cut = 1000
    part = strat.generate(df.iloc[:cut])
    pd.testing.assert_frame_equal(full.iloc[:cut - 10].reset_index(drop=True),
                                  part.iloc[:cut - 10].reset_index(drop=True))
    # every signal carries a stop on the correct side
    s = full[full["signal"] != 0]
    assert ((s["signal"] == 1) & (s["sl"] < df.loc[s.index, "close"]) |
            (s["signal"] == -1) & (s["sl"] > df.loc[s.index, "close"])).all()


# ------------------------------------------------------------------ backtester
def sig_frame(df, at, direction, sl, tp):
    s = pd.DataFrame({"signal": 0, "sl": np.nan, "tp": np.nan, "reason": ""}, index=df.index)
    s.loc[at, ["signal", "sl", "tp", "reason"]] = [direction, sl, tp, "test"]
    return s


def test_entry_next_open_at_ask_and_target():
    df = frame([100, 100, 101, 102, 104, 106], spread=10, rng=0.1)
    res = run_backtest(df, sig_frame(df, 1, 1, 99.0, 104.0), GOLD, cfg=BacktestConfig(risk_pct=1))
    t = res.trades.iloc[0]
    assert t.entry_time == df["time"].iat[2] and t.entry == pytest.approx(df["open"].iat[2] + 0.10)
    assert t.exit_reason == "target" and t.exit == pytest.approx(104.0)


def test_same_bar_sl_and_tp_assumes_stop():
    df = frame([100, 100, 100, 100], rng=0.1)
    df.loc[3, ["high", "low"]] = [110, 90]
    res = run_backtest(df, sig_frame(df, 1, 1, 95.0, 105.0), GOLD)
    assert res.trades.iloc[0].exit_reason.startswith("stop") and "same bar" in res.trades.iloc[0].exit_reason


def test_gap_through_stop_fills_at_open():
    df = frame([100, 100, 100, 100, 90], rng=0.1, opens=[100, 100, 100, 100, 91])
    res = run_backtest(df, sig_frame(df, 1, 1, 98.0, 110.0), GOLD)
    t = res.trades.iloc[0]
    assert t.exit == pytest.approx(91.0) and "gap" in t.exit_reason


def test_short_exits_on_ask():
    df = frame([100, 100, 99, 98, 96], spread=50, rng=0.1)
    res = run_backtest(df, sig_frame(df, 1, -1, 103.0, 97.0), GOLD)
    t = res.trades.iloc[0]
    assert t.entry == pytest.approx(df["open"].iat[2]) and t.exit_reason == "target"


def test_sizing_and_min_lot_rejection():
    assert position_size(10_000, 0.5, 5.0, GOLD) == pytest.approx(0.1)  # 50 USD / (500 ticks * 1 USD)
    df = frame([100, 100, 100, 100], rng=0.1)
    res = run_backtest(df, sig_frame(df, 1, 1, 50.0, 200.0), GOLD, cfg=BacktestConfig(initial_equity=100, risk_pct=0.5))
    assert res.trades.empty and "min lot" in res.rejections.iloc[0]["reason"]


def test_stop_mandatory():
    df = frame([100, 100, 100, 100])
    res = run_backtest(df, sig_frame(df, 1, 1, np.nan, 105.0), GOLD)
    assert res.trades.empty and "mandatory" in res.rejections.iloc[0]["reason"]


def test_costs_reduce_pnl_and_spread_stress():
    df = random_walk(4000, seed=5)
    sigs = REGISTRY["ema_crossover"]().generate(df)
    base = run_backtest(df, sigs, GOLD, CostModel())
    stressed = run_backtest(df, sigs, GOLD, CostModel(spread_mult=2.0, commission_per_lot_side=3.5, slippage_points=5))
    assert len(base.trades) > 10
    assert stressed.equity.iloc[-1] < base.equity.iloc[-1]
    m = compute_metrics(base.trades, base.equity, 10_000)
    assert m["total_trades"] == len(base.trades) and m["winning_trades"] + m["losing_trades"] == m["total_trades"]
    assert m["max_drawdown_pct"] <= 0


def test_runner_split_and_swap_conversion(tmp_path):
    from algotrade.backtesting.runner import cost_model_from_spec, load_spec, run_split, save_spec
    from algotrade.connectors.models import SymbolSpec
    from tests.fakes import SPEC
    spec = SymbolSpec(**{**SPEC, "sessions_quote": {}, "sessions_trade": {}, "swap_mode": 1, "swap_long": -30.0,
                         "swap_short": 10.0, "swap_rollover3days": 3})
    save_spec(str(tmp_path), spec)
    spec = load_spec(str(tmp_path), "GOLD")
    costs, notes = cost_model_from_spec(spec)
    assert costs.swap_long_per_lot == pytest.approx(30.0) and costs.swap_short_per_lot == pytest.approx(-10.0)  # 1 USD/point/lot
    assert costs.swap_triple_weekday == 2 and notes == []
    r = run_split(random_walk(3000), REGISTRY["donchian_breakout"](), spec, costs, BacktestConfig())
    assert r["in_sample"]["total_trades"] > 0 and r["holdout"]["total_trades"] > 0
    assert pd.Timestamp(r["split_time"]) == random_walk(3000)["time"].iat[2100]
