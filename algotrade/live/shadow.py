"""Shadow trading: run watchlist strategies on live broker bars, pass each signal through the real
risk engine and execution gate in SHADOW mode, and track a paper position with the backtester's own
fill rules so live results can be compared with the backtest.

Never sends an order: the gate is constructed with mode forced to shadow, whatever ALGOTRADE_MODE says.

Per bar close (M15 by default):
  1. fetch the last ``lookback`` COMPLETED bars from MT5 (the forming bar is excluded)
  2. strategy.generate(bars) -> signal on the last completed bar
  3. signal -> TradeIntent -> ExecutionGate.submit (risk checks against the live account, audit log)
  4. if approved, open a PAPER position: fills at the NEXT bar's open (ask for buys, bid for sells),
     plus the live spread of that bar; stop first when stop and target are in the same bar
  5. on later bars, update paper positions; closed paper trades go to the journal

Files (append-only JSONL): logs/shadow/signals.jsonl, logs/shadow/trades.jsonl; state in
data/state_shadow/ (separate from any demo/real state).
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd
import yaml

from ..config import ExecutionMode, Settings
from ..connectors.base import MT5Backend
from ..connectors.models import SymbolSpec, Timeframe
from ..execution import ExecutionGate
from ..market_data.collector import latest_bars
from ..risk import RiskEngine, RiskStateStore, TradeIntent, load_limits
from ..strategies import REGISTRY

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WatchItem:
    symbol: str
    strategy: str
    params: dict[str, Any] = field(default_factory=dict)
    timeframe: str = "M15"

    @property
    def key(self) -> str:
        return f"{self.symbol}:{self.strategy}:{self.timeframe}"

    def build(self):  # type: ignore[no-untyped-def]
        return REGISTRY[self.strategy](**self.params)


def load_watchlist(path: str = "config/watchlist.yaml") -> list[WatchItem]:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    items = []
    for w in raw.get("watchlist", []):
        if w["strategy"] not in REGISTRY:
            raise ValueError(f"unknown strategy {w['strategy']!r} in {path}")
        items.append(WatchItem(w["symbol"].upper(), w["strategy"], dict(w.get("params") or {}), w.get("timeframe", "M15")))
    return items


@dataclass
class PaperPosition:
    key: str
    symbol: str
    strategy: str
    direction: int
    signal_time: str
    lots: float
    sl: float
    tp: Optional[float]
    loss_per_lot_at_stop: float       # account currency, from the risk decision
    entry_time: Optional[str] = None  # set at the next bar's open
    entry: Optional[float] = None
    bars: int = 0
    reason: str = ""


class PaperBook:
    """Paper positions, persisted as JSON so a restart keeps them."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.open: dict[str, PaperPosition] = {}
        if self.path.exists():
            self.open = {k: PaperPosition(**v) for k, v in json.loads(self.path.read_text()).items()}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({k: asdict(v) for k, v in self.open.items()}, indent=2))

    def update(self, p: PaperPosition, bars: pd.DataFrame, point: float) -> Optional[dict[str, Any]]:
        """Advance one paper position over the completed bars after its signal. Returns the closed
        trade record, or None if it is still open. Same rules as the backtester."""
        after = bars[bars["time"] > pd.Timestamp(p.signal_time)].reset_index(drop=True)
        if after.empty:
            return None
        if p.entry is None:
            b = after.iloc[0]
            spr = float(b["spread"]) * point
            p.entry = float(b["open"]) + (spr if p.direction == 1 else 0.0)
            p.entry_time = str(b["time"])
        start = after[after["time"] >= pd.Timestamp(p.entry_time)]
        p.bars = len(start)
        for _, b in start.iterrows():
            spr = float(b["spread"]) * point
            o, h, lo = float(b["open"]), float(b["high"]), float(b["low"])
            if p.direction == 1:  # exits at bid
                if lo <= p.sl:
                    return self._close(p, b, min(o, p.sl) if o <= p.sl else p.sl, "stop")
                if p.tp and h >= p.tp:
                    return self._close(p, b, max(o, p.tp) if o >= p.tp else p.tp, "target")
            else:                 # exits at ask
                ah, al, ao = h + spr, lo + spr, o + spr
                if ah >= p.sl:
                    return self._close(p, b, max(ao, p.sl) if ao >= p.sl else p.sl, "stop")
                if p.tp and al <= p.tp:
                    return self._close(p, b, min(ao, p.tp) if ao <= p.tp else p.tp, "target")
        return None

    @staticmethod
    def _close(p: PaperPosition, bar: pd.Series, price: float, why: str) -> dict[str, Any]:
        stop_dist = abs(p.entry - p.sl) if p.entry is not None else 0.0
        per_price_per_lot = p.loss_per_lot_at_stop / stop_dist if stop_dist > 0 else 0.0
        net = (price - p.entry) * p.direction * per_price_per_lot * p.lots
        r = (price - p.entry) * p.direction / stop_dist if stop_dist > 0 else 0.0
        return {**asdict(p), "exit_time": str(bar["time"]), "exit": price, "exit_reason": why,
                "net": round(net, 2), "r_multiple": round(r, 3)}


class ShadowRunner:
    def __init__(self, backend: MT5Backend, settings: Settings, watchlist: list[WatchItem],
                 log_dir: str = "logs/shadow", state_dir: str = "data/state_shadow",
                 limits_path: str = "config/risk.yaml", lookback: int = 600,
                 research_path: str = "reports/research_M15.json",
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.backend, self.watchlist, self.lookback, self.clock = backend, watchlist, lookback, clock
        self.research_path = research_path
        shadow_settings = settings.model_copy(update={"mode": ExecutionMode.SHADOW})  # never sends
        self.log_dir = Path(log_dir)
        self.gate = ExecutionGate(backend, shadow_settings, RiskEngine(load_limits(limits_path), settings.symbol_list),
                                  RiskStateStore(state_dir), str(self.log_dir / "decisions.jsonl"), clock=clock)
        self.book = PaperBook(str(Path(state_dir) / "paper_positions.json"))
        self.last_bar: dict[str, str] = {}
        self.specs: dict[str, SymbolSpec] = {}

    def _write(self, name: str, rec: dict[str, Any]) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with (self.log_dir / name).open("a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def _research_row(self, w: WatchItem) -> Optional[dict[str, Any]]:
        if not hasattr(self, "_board"):
            p = Path(self.research_path)
            self._board = json.loads(p.read_text()).get("leaderboard", []) if p.exists() else []
        return next((b for b in self._board if b.get("symbol") == w.symbol and b.get("strategy") == w.strategy), None)

    def step(self) -> list[dict[str, Any]]:
        """Process every watchlist item once. Returns the events produced (for logging/tests)."""
        events: list[dict[str, Any]] = []
        bars_cache: dict[tuple[str, str], pd.DataFrame] = {}
        for w in self.watchlist:
            ck = (w.symbol, w.timeframe)
            if ck not in bars_cache:
                bars_cache[ck], _ = latest_bars(self.backend, w.symbol, Timeframe(w.timeframe), self.lookback)
            bars = bars_cache[ck]
            if bars.empty:
                continue
            spec = self.specs.get(w.symbol) or self.backend.symbol_info(w.symbol)
            self.specs[w.symbol] = spec
            # 1) advance an open paper position
            p = self.book.open.get(w.key)
            if p is not None:
                closed = self.book.update(p, bars, spec.point)
                if closed:
                    del self.book.open[w.key]
                    self._write("trades.jsonl", closed)
                    events.append({"event": "paper_close", **closed})
            # 2) new completed bar -> evaluate the strategy once
            last_t = str(bars["time"].iat[-1])
            if self.last_bar.get(w.key) == last_t:
                continue
            self.last_bar[w.key] = last_t
            sig = w.build().generate(bars).iloc[-1]
            if int(sig["signal"]) == 0:
                continue
            intent = TradeIntent(w.symbol, int(sig["signal"]), float(sig["sl"]),
                                 float(sig["tp"]) if pd.notna(sig["tp"]) else None, w.strategy, last_t,
                                 str(sig.get("reason", "")))
            if w.key in self.book.open:
                rec = {"event": "signal_skipped", "key": w.key, "bar": last_t, "why": "paper position already open",
                       "intent": asdict(intent)}
            else:
                res = self.gate.submit(intent, spec)
                d = res.decision
                rec = {"event": "signal", "key": w.key, "bar": last_t, "status": res.status, "note": res.note,
                       "intent": asdict(intent), "lots": d.lots if d else 0, "risk_amount": d.risk_amount if d else 0}
                if res.status == "shadow" and d is not None and d.lots > 0:
                    self.book.open[w.key] = PaperPosition(
                        w.key, w.symbol, w.strategy, intent.direction, last_t, d.lots, intent.sl, intent.tp,
                        d.risk_amount / d.lots if d.lots else 0.0, reason=intent.reason)
                    rec["paper_open"] = True
            try:  # advisory explanation only; it never changes the decision above
                from ..agents import explain_signal, narrate
                exp = explain_signal(bars, intent.direction, w.symbol, intent.sl, spec.point,
                                     research=self._research_row(w), risk={"status": rec.get("status", "skipped"),
                                                                           "note": rec.get("note", rec.get("why"))})
                rec["grade"], rec["explanation"] = exp.grade, narrate(exp)
            except Exception as exc:
                rec["explanation"] = f"(explanation unavailable: {exc})"
            self._write("signals.jsonl", {"time": self.clock().isoformat(), **rec})
            events.append(rec)
        self.book.save()
        return events

    def run(self, poll_s: float = 20.0, max_steps: Optional[int] = None) -> None:
        n = 0
        while max_steps is None or n < max_steps:
            try:
                for e in self.step():
                    log.info("%s", json.dumps(e, default=str)[:400])
            except Exception as exc:  # keep the loop alive across bridge hiccups; nothing is ever sent
                log.warning("shadow step failed: %s", exc)
            n += 1
            time.sleep(poll_s)


def shadow_report(log_dir: str = "logs/shadow") -> dict[str, Any]:
    p = Path(log_dir) / "trades.jsonl"
    sig = Path(log_dir) / "signals.jsonl"
    trades = pd.DataFrame([json.loads(x) for x in p.read_text().splitlines()]) if p.exists() else pd.DataFrame()
    sigs = pd.DataFrame([json.loads(x) for x in sig.read_text().splitlines()]) if sig.exists() else pd.DataFrame()
    out: dict[str, Any] = {"signals": int(len(sigs)),
                           "by_status": sigs["status"].value_counts().to_dict() if "status" in sigs else {}}
    if trades.empty:
        out["paper_trades"] = 0
        return out
    rows = {}
    for key, g in trades.groupby("key"):
        net = g["net"].astype(float)
        gl = -net[net <= 0].sum()
        rows[key] = {"trades": int(len(g)), "net": round(float(net.sum()), 2),
                     "profit_factor": round(float(net[net > 0].sum() / gl), 2) if gl > 0 else None,
                     "win_rate_pct": round(100 * float((net > 0).mean()), 1),
                     "avg_r": round(float(g["r_multiple"].astype(float).mean()), 3)}
    out["paper_trades"] = int(len(trades))
    out["by_strategy"] = rows
    return out
