"""Persistent risk state: day/week starting equity, peak equity, daily trade count, loss streak,
and the kill switch. Survives restarts so a restart cannot reset a breached daily limit."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class RiskState:
    day_key: str = ""
    day_start_equity: float = 0.0
    week_key: str = ""
    week_start_equity: float = 0.0
    peak_equity: float = 0.0
    trades_today: int = 0
    consecutive_losses: int = 0
    kill_switch: bool = False
    kill_reason: str = ""
    sent_order_ids: list[str] = field(default_factory=list)
    updated: str = ""

    def roll(self, equity: float, now: datetime) -> None:
        """Start a new day/week when the UTC date/ISO week changes; track peak equity."""
        day = now.strftime("%Y-%m-%d")
        y, w, _ = now.isocalendar()
        week = f"{y}-W{w:02d}"
        if day != self.day_key:
            self.day_key, self.day_start_equity, self.trades_today, self.consecutive_losses = day, equity, 0, 0
        if week != self.week_key:
            self.week_key, self.week_start_equity = week, equity
        self.peak_equity = max(self.peak_equity, equity)
        self.updated = now.isoformat()

    def record_closed_trade(self, net: float) -> None:
        self.consecutive_losses = self.consecutive_losses + 1 if net < 0 else 0

    def trip(self, reason: str) -> None:
        self.kill_switch, self.kill_reason = True, reason


class RiskStateStore:
    """JSON file plus an optional KILL_SWITCH file: creating ``<dir>/KILL_SWITCH`` stops all new
    entries immediately, without touching code or config. Only a person clears it."""

    def __init__(self, directory: str = "data/state"):
        self.dir = Path(directory)
        self.path = self.dir / "risk_state.json"
        self.kill_file = self.dir / "KILL_SWITCH"

    def load(self) -> RiskState:
        if not self.path.exists():
            return RiskState()
        return RiskState(**json.loads(self.path.read_text()))

    def save(self, state: RiskState) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        state.sent_order_ids = state.sent_order_ids[-500:]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), indent=2))
        os.replace(tmp, self.path)  # atomic on POSIX

    def kill_file_reason(self) -> Optional[str]:
        if self.kill_file.exists():
            return self.kill_file.read_text().strip() or "KILL_SWITCH file present"
        return None

    def reset_kill_switch(self, state: RiskState) -> None:
        """Manual reset by a person (CLI). Does not touch the day/week/peak figures."""
        state.kill_switch, state.kill_reason = False, ""
        if self.kill_file.exists():
            self.kill_file.unlink()
        self.save(state)
