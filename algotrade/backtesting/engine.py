"""Event-driven bar backtester for MT5 CFD/FX data.

Price model
    MT5 bars are BID prices. ask = bid + spread_points * point, using each bar's recorded
    spread, times ``spread_mult``, plus ``extra_spread_points`` for stress tests.
    Longs enter at ask and exit at bid; shorts enter at bid and exit at ask.
Timing
    A signal computed at the close of bar t is filled at the OPEN of bar t+1 (+ slippage).
    Never on the signal bar.
Stops and targets
    Checked on every bar from the entry bar onward. If price gaps through the stop at the
    open, the fill is at the open (worse than the stop). If both stop and target fall inside
    one bar and no tick data is given, the STOP is assumed to come first (conservative).
Sizing
    lots = risk_pct x equity / (stop distance in ticks x tick value), rounded DOWN to the
    broker's volume step. A trade is REJECTED (recorded, not taken) if that is below the
    broker minimum lot, or if the stop is closer than the broker stop level.
Costs
    spread (via bid/ask), commission per lot per side, slippage in points, and optional swap
    per lot per night (triple on ``swap_triple_weekday``).
P&L conversion
    profit = price move / tick_size x tick_value x lots. tick_value comes from the broker and
    is exact for symbols whose profit currency equals the account currency (XAUUSD and
    NAS100 on a USD account). For other pairs it is the value at download time.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    point: float
    tick_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int = 0
    digits: int = 2

    @classmethod
    def from_symbol_spec(cls, s, account_currency: str = "USD") -> "InstrumentSpec":  # type: ignore[no-untyped-def]
        """Uses the broker tick value, except when the profit currency is the account currency and the
        tick value disagrees with contract_size x tick_size. Alpari demo reports XAUUSD tick value 0.1 for a
        100 oz contract; MT5's OrderCalcProfit confirmed 1.0. The ratio-based results (PF, % drawdown) do
        not depend on this, but lot sizes and minimum-lot rejections do."""
        tv = s.trade_tick_value_loss or s.trade_tick_value
        if s.currency_profit == account_currency and s.trade_contract_size > 0:
            expect = s.trade_contract_size * s.trade_tick_size
            if expect > 0 and abs(tv / expect - 1) > 0.02:
                tv = expect
        return cls(s.name, s.point, s.trade_tick_size, tv, s.volume_min, s.volume_max, s.volume_step,
                   s.trade_stops_level, s.digits)


@dataclass(frozen=True)
class CostModel:
    commission_per_lot_side: float = 0.0
    slippage_points: float = 0.0
    spread_mult: float = 1.0
    extra_spread_points: float = 0.0
    swap_long_per_lot: float = 0.0
    swap_short_per_lot: float = 0.0
    swap_triple_weekday: int = 2  # Wednesday (Monday=0)


@dataclass(frozen=True)
class BacktestConfig:
    initial_equity: float = 10_000.0
    risk_pct: float = 0.5
    exit_on_opposite: bool = True
    max_bars_in_trade: int | None = None


@dataclass
class Trade:
    direction: int
    signal_time: pd.Timestamp
    entry_time: pd.Timestamp
    entry: float
    sl: float
    tp: float
    lots: float
    reason: str = ""
    exit_time: pd.Timestamp | None = None
    exit: float | None = None
    exit_reason: str = ""
    gross: float = 0.0
    commission: float = 0.0
    swap: float = 0.0
    net: float = 0.0
    bars: int = 0
    spread_cost: float = 0.0


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    equity: pd.Series
    rejections: pd.DataFrame
    config: dict[str, Any] = field(default_factory=dict)


def round_lots(lots: float, spec: InstrumentSpec) -> float:
    steps = math.floor(lots / spec.volume_step + 1e-9)
    return round(min(steps * spec.volume_step, spec.volume_max), 8)


def position_size(equity: float, risk_pct: float, stop_distance: float, spec: InstrumentSpec) -> float:
    if stop_distance <= 0:
        return 0.0
    loss_per_lot = stop_distance / spec.tick_size * spec.tick_value
    return round_lots(equity * risk_pct / 100.0 / loss_per_lot, spec)


def run_backtest(bars: pd.DataFrame, signals: pd.DataFrame, spec: InstrumentSpec, costs: CostModel = CostModel(),
                 cfg: BacktestConfig = BacktestConfig()) -> BacktestResult:
    """bars: time/open/high/low/close/spread (bid). signals: same index, columns signal (+1/-1/0), sl, tp, reason."""
    n = len(bars)
    t_ = bars["time"].to_numpy()
    o, h, lo, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    spr = (bars["spread"].to_numpy(float) * costs.spread_mult + costs.extra_spread_points) * spec.point
    slip = costs.slippage_points * spec.point
    sig = signals["signal"].fillna(0).to_numpy(int)
    s_sl, s_tp = signals["sl"].to_numpy(float), signals["tp"].to_numpy(float)
    reasons = signals["reason"].to_numpy(object) if "reason" in signals else np.full(n, "", dtype=object)
    server_day = (pd.to_datetime(bars["server_epoch"], unit="s") if "server_epoch" in bars else
                  pd.to_datetime(bars["time"])).dt.normalize().to_numpy()

    equity_closed = cfg.initial_equity
    eq_curve = np.full(n, np.nan)
    trades: list[Trade] = []
    rejects: list[dict[str, Any]] = []
    pos: Trade | None = None
    pending: tuple[int, int] | None = None  # (direction, signal row)
    pending_exit = False

    def pnl(tr: Trade, price: float) -> float:
        return (price - tr.entry) * tr.direction / spec.tick_size * spec.tick_value * tr.lots

    def close(tr: Trade, i: int, price: float, why: str) -> None:
        nonlocal equity_closed
        tr.exit_time, tr.exit, tr.exit_reason = pd.Timestamp(t_[i]), price, why
        tr.gross = pnl(tr, price)
        tr.commission += costs.commission_per_lot_side * tr.lots
        tr.net = tr.gross - tr.commission - tr.swap
        equity_closed += tr.net
        trades.append(tr)

    for i in range(n):
        ask_o, ask_h, ask_l = o[i] + spr[i], h[i] + spr[i], lo[i] + spr[i]
        # 1) pending exit from opposite signal at this open
        if pos is not None and pending_exit:
            px = (o[i] - slip) if pos.direction == 1 else (ask_o + slip)
            close(pos, i, px, "opposite signal")
            pos, pending_exit = None, False
        # 2) pending entry at this open
        if pending is not None and pos is None:
            d, j = pending
            entry = (ask_o + slip) if d == 1 else (o[i] - slip)
            sl, tp = s_sl[j], s_tp[j]
            dist = abs(entry - sl) if not np.isnan(sl) else np.nan
            why = ""
            if np.isnan(sl):
                why = "no stop-loss (mandatory)"
            elif (d == 1 and sl >= entry) or (d == -1 and sl <= entry):
                why = "stop on wrong side of entry after gap"
            elif dist < spec.stops_level_points * spec.point:
                why = f"stop closer than broker stop level ({spec.stops_level_points} pts)"
            lots = 0.0 if why else position_size(equity_closed, cfg.risk_pct, dist, spec)
            if not why and lots < spec.volume_min:
                why = f"min lot {spec.volume_min} exceeds {cfg.risk_pct}% risk (size {lots:.4f})"
            if why:
                rejects.append({"time": pd.Timestamp(t_[i]), "direction": d, "reason": why})
            else:
                pos = Trade(d, pd.Timestamp(t_[j]), pd.Timestamp(t_[i]), entry, sl, tp, lots, str(reasons[j] or ""))
                pos.commission = costs.commission_per_lot_side * lots
                pos.spread_cost = spr[i] / spec.tick_size * spec.tick_value * lots
        pending = None
        # 3) manage open position within bar i
        if pos is not None:
            if i > 0 and pos.entry_time < pd.Timestamp(t_[i]) and server_day[i] != server_day[i - 1]:
                nights = 3 if pd.Timestamp(server_day[i - 1]).weekday() == costs.swap_triple_weekday else 1
                pos.swap -= nights * pos.lots * (costs.swap_long_per_lot if pos.direction == 1 else costs.swap_short_per_lot)
            pos.bars += 1
            if pos.direction == 1:
                hit_sl, hit_tp = lo[i] <= pos.sl, (not np.isnan(pos.tp)) and h[i] >= pos.tp
                if hit_sl:
                    close(pos, i, min(o[i], pos.sl) - slip if o[i] <= pos.sl else pos.sl - slip,
                          "stop" + (" (gap)" if o[i] <= pos.sl else "") + (" (SL+TP same bar: stop assumed)" if hit_tp else ""))
                    pos = None
                elif hit_tp:
                    close(pos, i, max(o[i], pos.tp) if o[i] >= pos.tp else pos.tp, "target")
                    pos = None
            else:
                hit_sl, hit_tp = ask_h >= pos.sl, (not np.isnan(pos.tp)) and ask_l <= pos.tp
                if hit_sl:
                    close(pos, i, max(ask_o, pos.sl) + slip if ask_o >= pos.sl else pos.sl + slip,
                          "stop" + (" (gap)" if ask_o >= pos.sl else "") + (" (SL+TP same bar: stop assumed)" if hit_tp else ""))
                    pos = None
                elif hit_tp:
                    close(pos, i, min(ask_o, pos.tp) if ask_o <= pos.tp else pos.tp, "target")
                    pos = None
            if pos is not None and cfg.max_bars_in_trade and pos.bars >= cfg.max_bars_in_trade:
                close(pos, i, c[i] if pos.direction == 1 else c[i] + spr[i], "time exit")
                pos = None
        # 4) signal at close of bar i -> act at bar i+1
        if sig[i] != 0 and i + 1 < n:
            if pos is None:
                pending = (int(sig[i]), i)
            elif cfg.exit_on_opposite and sig[i] == -pos.direction:
                pending_exit, pending = True, (int(sig[i]), i)
        # 5) mark to market
        open_pnl = 0.0 if pos is None else pnl(pos, c[i] if pos.direction == 1 else c[i] + spr[i]) - pos.commission - pos.swap
        eq_curve[i] = equity_closed + open_pnl

    if pos is not None:  # close at last bar so results include it, flagged
        close(pos, n - 1, c[-1] if pos.direction == 1 else c[-1] + spr[-1], "end of data")
        eq_curve[-1] = equity_closed

    tdf = pd.DataFrame([asdict(x) for x in trades])
    return BacktestResult(tdf, pd.Series(eq_curve, index=pd.to_datetime(bars["time"]), name="equity"),
                          pd.DataFrame(rejects), {"costs": asdict(costs), "config": asdict(cfg), "spec": asdict(spec)})
