"""Risk limits. Defaults follow the project spec; a YAML file can only make them STRICTER than the
hard caps below (a typo cannot raise risk to 10% per trade)."""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Optional

import yaml

# Hard ceilings. Changing these is a code change that goes through review, not a config edit.
HARD_CAPS = {"risk_pct": 1.0, "max_risk_pct": 1.0, "daily_loss_pct": 5.0, "weekly_loss_pct": 10.0,
             "max_drawdown_pct": 20.0, "max_positions": 5, "max_positions_per_symbol": 2}


@dataclass(frozen=True)
class RiskLimits:
    risk_pct: float = 0.5                 # risk per trade, % of equity
    max_risk_pct: float = 1.0             # absolute ceiling per trade after rounding
    daily_loss_pct: float = 2.0           # vs equity at the start of the (UTC) day
    weekly_loss_pct: float = 5.0          # vs equity at the start of the ISO week
    max_drawdown_pct: float = 10.0        # vs highest recorded equity
    max_positions: int = 2                # open positions opened by this platform (magic range)
    max_positions_per_symbol: int = 1
    min_reward_risk: float = 1.0          # TP distance / SL distance; 0 disables
    max_spread_points: dict[str, float] = field(default_factory=lambda: {"XAUUSD": 40.0, "NAS100": 40.0})
    allowed_sessions: tuple[str, ...] = ()  # algotrade.regime session names; empty = any
    news_blackouts: tuple[tuple[str, str], ...] = ()  # (start ISO UTC, end ISO UTC)
    max_trades_per_day: int = 10
    cooldown_after_losses: int = 3        # consecutive losses that pause new entries for the rest of the day
    magic_min: int = 70_000_000
    magic_max: int = 79_999_999

    def __post_init__(self) -> None:
        for k, cap in HARD_CAPS.items():
            if getattr(self, k) > cap:
                raise ValueError(f"{k}={getattr(self, k)} exceeds the hard cap {cap}")
            if getattr(self, k) <= 0:
                raise ValueError(f"{k} must be positive")
        if self.risk_pct > self.max_risk_pct:
            raise ValueError("risk_pct cannot exceed max_risk_pct")


def load_limits(path: Optional[str] = None) -> RiskLimits:
    """Load config/risk.yaml (or ``path``). Missing file -> defaults."""
    p = Path(path or "config/risk.yaml")
    if not p.exists():
        return RiskLimits()
    raw: dict[str, Any] = yaml.safe_load(p.read_text()) or {}
    known = {f.name for f in fields(RiskLimits)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"unknown risk settings in {p}: {sorted(unknown)}")
    if "allowed_sessions" in raw:
        raw["allowed_sessions"] = tuple(raw["allowed_sessions"] or ())
    if "news_blackouts" in raw:
        raw["news_blackouts"] = tuple(tuple(x) for x in (raw["news_blackouts"] or ()))
    return replace(RiskLimits(), **raw)
