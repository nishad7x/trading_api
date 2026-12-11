"""Deterministic analyst agents. Each looks at one aspect of the market at the signal bar and
returns a stance (supports / opposes / neutral) with the facts behind it. The coordinator combines
them into a confluence grade (A*/A/B/C) and a plain-English summary.

Everything here is computed from bars <= the signal bar, so it can be checked and reproduced.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd

from ..indicators import adx, atr, ema, macd, relative_volume, rsi
from ..market_structure import SMCConfig, liquidity_sweeps, market_structure, premium_discount
from ..regime import classify_regime

SUPPORTS, OPPOSES, NEUTRAL = "supports", "opposes", "neutral"


@dataclass
class AgentReport:
    agent: str
    stance: str                      # supports | opposes | neutral (relative to the trade direction)
    facts: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Explanation:
    symbol: str
    direction: int
    bar_time: str
    grade: str
    supports: int
    opposes: int
    reports: list[AgentReport]
    summary: str
    research: Optional[dict[str, Any]] = None
    risk: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _f(x: float, nd: int = 2) -> str:
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{nd}f}"


def trend_agent(df: pd.DataFrame, d: int) -> AgentReport:
    c = df["close"]
    e50, e200 = ema(c, 50).iat[-1], ema(c, 200).iat[-1]
    ax = adx(df)["adx"].iat[-1]
    side = 1 if (c.iat[-1] > e200 and e50 > e200) else -1 if (c.iat[-1] < e200 and e50 < e200) else 0
    stance = NEUTRAL if side == 0 else SUPPORTS if side == d else OPPOSES
    facts = [f"close {_f(c.iat[-1])} vs EMA50 {_f(e50)} / EMA200 {_f(e200)}: "
             + {1: "uptrend", -1: "downtrend", 0: "no clear trend"}[side],
             f"ADX {_f(ax, 1)} ({'trending' if ax >= 25 else 'weak/ranging' if ax < 20 else 'moderate'})"]
    return AgentReport("trend", stance, facts, {"ema50": e50, "ema200": e200, "adx": ax, "trend": side})


def momentum_agent(df: pd.DataFrame, d: int) -> AgentReport:
    r = rsi(df["close"]).iat[-1]
    h = macd(df["close"])["hist"]
    rising = h.iat[-1] > h.iat[-2]
    score = (1 if (r > 50) == (d == 1) else -1) + (1 if rising == (d == 1) else -1)
    stance = SUPPORTS if score == 2 else OPPOSES if score == -2 else NEUTRAL
    facts = [f"RSI14 {_f(r, 1)}" + (" (overbought)" if r > 70 else " (oversold)" if r < 30 else ""),
             f"MACD histogram {'rising' if rising else 'falling'} ({_f(h.iat[-1], 3)})"]
    return AgentReport("momentum", stance, facts, {"rsi": r, "macd_hist": h.iat[-1], "macd_rising": bool(rising)})


def structure_agent(df: pd.DataFrame, d: int) -> AgentReport:
    ms = market_structure(df, SMCConfig())
    pos = premium_discount(df, ms).iat[-1]
    sw = liquidity_sweeps(df, ms).tail(6)
    last_ev = ms[ms["event"] != 0].tail(1)
    tr = int(ms["trend"].iat[-1])
    facts = []
    if not last_ev.empty:
        facts.append(f"last structure break: {last_ev['kind'].iat[0]} "
                     f"{'bullish' if last_ev['event'].iat[0] > 0 else 'bearish'} at {_f(last_ev['level'].iat[0])}")
    facts.append(f"price at {_f(100 * pos, 0)}% of the swing range ({'premium' if pos > 0.5 else 'discount'})"
                 if pd.notna(pos) else "no confirmed swing range yet")
    if (sw == d).any():
        facts.append("liquidity sweep in the trade direction within the last 6 bars")
    if (sw == -d).any():
        facts.append("liquidity sweep AGAINST the trade direction within the last 6 bars")
    good_loc = pd.notna(pos) and ((d == 1 and pos < 0.5) or (d == -1 and pos > 0.5))
    pts = (1 if tr == d else -1 if tr == -d else 0) + (1 if good_loc else 0)
    stance = SUPPORTS if pts >= 1 else OPPOSES if pts < 0 else NEUTRAL
    return AgentReport("structure", stance, facts, {"structure_trend": tr, "range_position": pos})


def volatility_agent(df: pd.DataFrame, d: int) -> AgentReport:
    reg = classify_regime(df).iloc[-1]
    a = atr(df).iat[-1]
    facts = [f"volatility {reg['vol_regime']} (ATR14 {_f(a)}, percentile {_f(100 * reg['vol_pct'], 0)})",
             f"trend regime {reg['trend_regime']}, session {reg['session']}"]
    stance = OPPOSES if reg["vol_regime"] == "high" and reg["session"] in ("late",) else NEUTRAL
    return AgentReport("volatility", stance, facts, {"vol_regime": reg["vol_regime"], "trend_regime": reg["trend_regime"],
                                                     "session": reg["session"], "atr": a})


def volume_agent(df: pd.DataFrame, d: int) -> AgentReport:
    tod = pd.to_datetime(df["time"]).dt.strftime("%H:%M")
    rv = relative_volume(df["tick_volume"], 20, by=tod).iat[-1]
    stance = SUPPORTS if rv >= 1.2 else OPPOSES if rv < 0.7 else NEUTRAL
    facts = [f"tick volume {_f(rv)}x its usual level for this time of day "
             "(broker tick activity, not exchange volume)"]
    return AgentReport("volume", stance, facts, {"relative_tick_volume": rv})


def cost_agent(df: pd.DataFrame, d: int, sl: Optional[float], point: float) -> AgentReport:
    spr = float(df["spread"].iat[-1])
    med = float(df["spread"].tail(500).median())
    facts = [f"spread {spr:.0f} pts (recent median {med:.0f})"]
    stance = NEUTRAL
    if sl:
        dist_pts = abs(float(df["close"].iat[-1]) - sl) / point
        share = spr / dist_pts if dist_pts else np.nan
        facts.append(f"spread is {_f(100 * share, 1)}% of the stop distance")
        if share > 0.15:
            stance = OPPOSES
    if spr > 2 * med:
        stance = OPPOSES
        facts.append("spread is more than twice its median")
    return AgentReport("costs", stance, facts, {"spread": spr, "spread_median": med})


AGENTS = (trend_agent, momentum_agent, structure_agent, volatility_agent, volume_agent)


def explain_signal(bars: pd.DataFrame, direction: int, symbol: str, sl: Optional[float] = None,
                   point: float = 0.01, research: Optional[dict[str, Any]] = None,
                   risk: Optional[dict[str, Any]] = None) -> Explanation:
    """Run every agent on bars up to and including the signal bar."""
    reports = [a(bars, direction) for a in AGENTS] + [cost_agent(bars, direction, sl, point)]
    sup = sum(r.stance == SUPPORTS for r in reports)
    opp = sum(r.stance == OPPOSES for r in reports)
    net = sup - opp
    grade = "A*" if opp == 0 and sup >= 4 else "A" if net >= 3 else "B" if net >= 1 else "C"
    side = "BUY" if direction == 1 else "SELL"
    lines = [f"{side} {symbol} at bar {bars['time'].iat[-1]}: grade {grade} "
             f"({sup} factors support, {opp} oppose)."]
    for r in reports:
        lines.append(f"- {r.agent} [{r.stance}]: " + "; ".join(r.facts))
    if research:
        lines.append(f"- research: hold-out PF {research.get('holdout_pf')}, {research.get('holdout_trades')} trades, "
                     f"verdict '{research.get('verdict')}'")
    if risk:
        lines.append(f"- risk engine: {risk.get('status')}" + (f" ({risk.get('note')})" if risk.get("note") else ""))
    lines.append("This is an explanation of a rule-based signal, not a forecast or advice.")
    return Explanation(symbol, direction, str(bars["time"].iat[-1]), grade, sup, opp, reports, "\n".join(lines),
                       research, risk)
