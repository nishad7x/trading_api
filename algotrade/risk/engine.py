"""Pre-trade risk checks and position sizing.

``RiskEngine.evaluate`` is a pure function of (intent, account, our positions, symbol spec, tick,
time, state). It never sends anything. Every check is reported, passed or not, so each decision is
explainable and can be written to the audit log.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Optional

import pandas as pd

from ..connectors.models import AccountInfo, Position, SymbolSpec, Tick
from ..regime import session_of
from .limits import RiskLimits
from .state import RiskState


@dataclass(frozen=True)
class TradeIntent:
    """What a strategy (or an agent) wants. It carries NO size: size is decided here."""
    symbol: str
    direction: int            # +1 buy, -1 sell
    sl: float
    tp: Optional[float]
    strategy: str
    signal_time: str
    reason: str = ""
    risk_pct: Optional[float] = None   # may only LOWER the configured risk


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Decision:
    approved: bool
    lots: float = 0.0
    entry_price: float = 0.0
    risk_amount: float = 0.0
    risk_pct: float = 0.0
    checks: list[Check] = field(default_factory=list)

    @property
    def failures(self) -> list[str]:
        return [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["failures"] = self.failures
        return d


def floor_lots(lots: float, spec: SymbolSpec) -> float:
    steps = math.floor(lots / spec.volume_step + 1e-9)
    return round(min(steps * spec.volume_step, spec.volume_max), 8)


def loss_per_lot(stop_distance: float, spec: SymbolSpec) -> float:
    tv = spec.trade_tick_value_loss or spec.trade_tick_value
    return stop_distance / spec.trade_tick_size * tv


class RiskEngine:
    def __init__(self, limits: RiskLimits, allowed_symbols: tuple[str, ...]):
        self.limits = limits
        self.allowed_symbols = tuple(s.upper() for s in allowed_symbols)

    def ours(self, positions: list[Position]) -> list[Position]:
        """Only positions opened by this platform. Manual trades and other EAs are never counted
        as ours and never touched; they still affect account equity, which the loss limits use."""
        return [p for p in positions if self.limits.magic_min <= p.magic <= self.limits.magic_max]

    def evaluate(self, intent: TradeIntent, account: AccountInfo, positions: list[Position], spec: SymbolSpec,
                 tick: Tick, now: datetime, state: RiskState, canonical_symbol: Optional[str] = None,
                 kill_reason: Optional[str] = None, broker_loss_per_lot: Optional[float] = None) -> Decision:
        """``broker_loss_per_lot``: the broker's own OrderCalcProfit loss for 1 lot from entry to the stop
        (positive number, account currency). When given it is used for sizing, because it is exactly
        what the broker will book; the symbol's tick value is then only cross-checked."""
        L = self.limits
        checks: list[Check] = []

        def add(name: str, ok: bool, detail: str) -> None:
            checks.append(Check(name, bool(ok), detail))

        state.roll(account.equity, now)
        sym = (canonical_symbol or intent.symbol).upper()
        entry = tick.ask if intent.direction == 1 else tick.bid
        ours = self.ours(positions)

        # --- hard stops
        if kill_reason and not state.kill_switch:
            state.trip(kill_reason)
        add("kill_switch", not state.kill_switch, state.kill_reason or "off")
        add("account_trading", account.trade_allowed and account.trade_expert,
            f"trade_allowed={account.trade_allowed} trade_expert={account.trade_expert}")
        add("symbol_allowed", sym in self.allowed_symbols, f"{sym} in {self.allowed_symbols}")
        mode_ok = spec.trade_mode == 4 or (spec.trade_mode == 1 and intent.direction == 1) or \
            (spec.trade_mode == 2 and intent.direction == -1)
        add("symbol_trade_mode", mode_ok, f"SYMBOL_TRADE_MODE={spec.trade_mode}")
        add("direction", intent.direction in (1, -1), f"direction={intent.direction}")

        # --- stop-loss and target geometry
        dist = (entry - intent.sl) * intent.direction if intent.sl else float("nan")
        min_dist = (spec.trade_stops_level + spec.trade_freeze_level) * spec.point
        sl_ok = bool(intent.sl) and dist > 0 and dist >= min_dist
        add("stop_loss", sl_ok, f"sl={intent.sl} distance={dist:.{spec.digits}f} min={min_dist:.{spec.digits}f}"
            if intent.sl else "missing (mandatory)")
        if intent.tp:
            tp_dist = (intent.tp - entry) * intent.direction
            rr = tp_dist / dist if sl_ok else float("nan")
            add("take_profit", tp_dist > 0 and (L.min_reward_risk <= 0 or rr >= L.min_reward_risk),
                f"tp={intent.tp} reward:risk={rr:.2f} min={L.min_reward_risk}")

        # --- market conditions
        spread_pts = (tick.ask - tick.bid) / spec.point
        max_spread = L.max_spread_points.get(sym)
        add("spread", max_spread is None or spread_pts <= max_spread, f"{spread_pts:.1f} pts (max {max_spread})")
        sess = session_of(pd.Series([pd.Timestamp(now)])).iat[0]
        add("session", not L.allowed_sessions or sess in L.allowed_sessions,
            f"{sess} (allowed {L.allowed_sessions or 'any'})")
        ts = pd.Timestamp(now)
        blackout = next((w for w in L.news_blackouts if pd.Timestamp(w[0]) <= ts <= pd.Timestamp(w[1])), None)
        add("news_blackout", blackout is None, f"inside {blackout}" if blackout else "clear")

        # --- account limits (equity includes floating P&L of ALL positions, ours or not)
        eq = account.equity
        day_dd = 100 * (eq / state.day_start_equity - 1) if state.day_start_equity else 0.0
        week_dd = 100 * (eq / state.week_start_equity - 1) if state.week_start_equity else 0.0
        peak_dd = 100 * (eq / state.peak_equity - 1) if state.peak_equity else 0.0
        add("daily_loss", day_dd > -L.daily_loss_pct, f"{day_dd:.2f}% (limit -{L.daily_loss_pct}%)")
        add("weekly_loss", week_dd > -L.weekly_loss_pct, f"{week_dd:.2f}% (limit -{L.weekly_loss_pct}%)")
        add("max_drawdown", peak_dd > -L.max_drawdown_pct, f"{peak_dd:.2f}% from peak (limit -{L.max_drawdown_pct}%)")
        if peak_dd <= -L.max_drawdown_pct and not state.kill_switch:
            state.trip(f"max drawdown {peak_dd:.2f}% breached at {now.isoformat()}; manual reset required")
        add("max_positions", len(ours) < L.max_positions, f"{len(ours)} open (max {L.max_positions})")
        same = [p for p in ours if p.symbol == intent.symbol]
        add("max_positions_per_symbol", len(same) < L.max_positions_per_symbol,
            f"{len(same)} open on {intent.symbol} (max {L.max_positions_per_symbol})")
        add("trades_per_day", state.trades_today < L.max_trades_per_day,
            f"{state.trades_today} today (max {L.max_trades_per_day})")
        add("loss_streak", state.consecutive_losses < L.cooldown_after_losses,
            f"{state.consecutive_losses} consecutive losses today (pause at {L.cooldown_after_losses})")

        # --- broker tick value sanity: for a profit currency equal to the account currency, one tick on one
        # lot must be worth contract_size x tick_size. A mismatch means sizing would be wrong by that factor.
        tv = spec.trade_tick_value_loss or spec.trade_tick_value
        if broker_loss_per_lot is not None and sl_ok:
            implied = broker_loss_per_lot / (dist / spec.trade_tick_size)
            add("tick_value", broker_loss_per_lot > 0,
                f"broker OrderCalcProfit: {broker_loss_per_lot:.2f} {account.currency}/lot to stop = "
                f"{implied:g} per tick (symbol spec says {tv})")
        elif spec.currency_profit and spec.currency_profit == account.currency and spec.trade_contract_size > 0:
            expect = spec.trade_contract_size * spec.trade_tick_size
            add("tick_value", expect > 0 and abs(tv / expect - 1) <= 0.02,
                f"broker tick value {tv} vs contract x tick size {expect:g} {account.currency}")

        # --- sizing (only meaningful with a valid stop)
        lots = risk_amt = risk_pct = 0.0
        want = min(intent.risk_pct or L.risk_pct, L.risk_pct)
        if sl_ok:
            per_lot = broker_loss_per_lot if broker_loss_per_lot else loss_per_lot(dist, spec)
            lots = floor_lots(eq * want / 100 / per_lot, spec) if per_lot > 0 else 0.0
            risk_amt = lots * per_lot
            risk_pct = 100 * risk_amt / eq if eq > 0 else float("inf")
            add("position_size", lots >= spec.volume_min and risk_pct <= L.max_risk_pct,
                f"{lots} lots risks {risk_amt:.2f} {account.currency} = {risk_pct:.3f}% "
                f"(target {want}%, min lot {spec.volume_min}, cap {L.max_risk_pct}%)")
        else:
            add("position_size", False, "no valid stop-loss, cannot size")

        approved = all(c.passed for c in checks)
        return Decision(approved, lots if approved else 0.0, entry, round(risk_amt, 2), round(risk_pct, 4), checks)
