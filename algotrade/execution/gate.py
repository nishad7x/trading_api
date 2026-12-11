"""The single path from a TradeIntent to the broker.

    intent -> RiskEngine.evaluate -> audit log -> mode gate -> order_check -> order_send

Modes (from settings only; nothing here ever changes the mode):
  backtest / shadow  never send. The decision and the would-be order are logged.
  demo               send only if the broker reports the account as DEMO.
  real               refused unless REAL_TRADING_ENABLED=true, the broker reports a REAL account whose
                     login equals REAL_TRADING_CONFIRM_LOGIN, AND a person approves this specific order
                     through the ``approver`` callback. There is no default approver.

Only market entries with a stop-loss are built here. This module never modifies or closes a
position, so manual trades and other EAs' positions cannot be touched from here.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import ExecutionMode, Settings
from ..connectors.base import MT5Backend, MT5Error
from ..connectors.diagnostics import ORDER_TYPE_BUY, TRADE_ACTION_DEAL, pick_filling
from ..connectors.models import AccountMode, OrderRequest, SymbolSpec
from ..risk import Decision, RiskEngine, RiskStateStore, TradeIntent

log = logging.getLogger(__name__)
ORDER_TYPE_SELL = 1
RETCODE_DONE = (10008, 10009, 10010)  # placed, done, done partially
STRATEGY_MAGIC_BASE = 70_000_000


def magic_for(strategy: str) -> int:
    """Stable magic number per strategy inside the platform range 70000000-79999999."""
    return STRATEGY_MAGIC_BASE + int(hashlib.sha256(strategy.encode()).hexdigest(), 16) % 10_000_000


def client_order_id(intent: TradeIntent) -> str:
    key = f"{intent.strategy}|{intent.symbol}|{intent.direction}|{intent.signal_time}"
    return hashlib.sha256(key.encode()).hexdigest()[:12]


@dataclass
class GateResult:
    status: str                    # rejected | shadow | refused | check_failed | sent | send_failed | duplicate
    decision: Optional[Decision] = None
    request: Optional[dict[str, Any]] = None
    broker: dict[str, Any] = field(default_factory=dict)
    note: str = ""


class ExecutionGate:
    def __init__(self, backend: MT5Backend, settings: Settings, engine: RiskEngine, store: RiskStateStore,
                 audit_path: str = "logs/decisions.jsonl",
                 approver: Optional[Callable[[OrderRequest, Decision], bool]] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.backend, self.settings, self.engine, self.store = backend, settings, engine, store
        self.audit = Path(audit_path)
        self.approver = approver
        self.clock = clock

    def _audit(self, intent: TradeIntent, res: GateResult) -> None:
        self.audit.parent.mkdir(parents=True, exist_ok=True)
        rec = {"time": self.clock().isoformat(), "mode": self.settings.mode.value, "intent": intent.__dict__,
               "status": res.status, "note": res.note, "request": res.request, "broker": res.broker,
               "decision": res.decision.to_dict() if res.decision else None}
        with self.audit.open("a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def _finish(self, intent: TradeIntent, res: GateResult) -> GateResult:
        self._audit(intent, res)
        log.info("%s %s %s: %s %s", intent.strategy, intent.symbol, intent.direction, res.status, res.note)
        return res

    def submit(self, intent: TradeIntent, spec: Optional[SymbolSpec] = None,
               canonical_symbol: Optional[str] = None) -> GateResult:
        state = self.store.load()
        coid = client_order_id(intent)
        if coid in state.sent_order_ids:
            return self._finish(intent, GateResult("duplicate", note=f"intent {coid} was already sent"))
        account = self.backend.account_info()
        spec = spec or self.backend.symbol_info(intent.symbol)
        tick = self.backend.tick(intent.symbol)
        positions = self.backend.positions()
        decision = self.engine.evaluate(intent, account, positions, spec, tick, self.clock(), state,
                                        canonical_symbol, self.store.kill_file_reason(),
                                        self._broker_loss_per_lot(intent, tick))
        self.store.save(state)  # persist rolled day/week, peak and any kill-switch trip
        if not decision.approved:
            return self._finish(intent, GateResult("rejected", decision, note="; ".join(decision.failures)))

        req = OrderRequest(action=TRADE_ACTION_DEAL, symbol=intent.symbol, volume=decision.lots,
                           type=ORDER_TYPE_BUY if intent.direction == 1 else ORDER_TYPE_SELL,
                           price=decision.entry_price, sl=round(intent.sl, spec.digits),
                           tp=round(intent.tp, spec.digits) if intent.tp else 0.0, deviation=20,
                           magic=magic_for(intent.strategy), comment=f"at:{intent.strategy[:16]}:{coid[:8]}",
                           type_filling=pick_filling(spec.filling_mode), client_order_id=coid)
        reqd = req.model_dump()
        mode = self.settings.mode
        if mode in (ExecutionMode.BACKTEST, ExecutionMode.SHADOW):
            return self._finish(intent, GateResult("shadow", decision, reqd, note="approved by risk; NOT sent (shadow)"))
        if mode == ExecutionMode.DEMO and account.trade_mode != AccountMode.DEMO:
            return self._finish(intent, GateResult("refused", decision, reqd,
                                                   note=f"mode=demo but broker reports a {account.trade_mode.value} account"))
        if mode == ExecutionMode.REAL:
            why = self._real_guard(account.login, account.trade_mode)
            if why is None and (self.approver is None or not self.approver(req, decision)):
                why = "no manual approval for this order"
            if why:
                return self._finish(intent, GateResult("refused", decision, reqd, note=why))

        chk = self.backend.order_check(req)
        if chk.retcode != 0:
            return self._finish(intent, GateResult("check_failed", decision, reqd, chk.model_dump(),
                                                   note=f"order_check retcode {chk.retcode} {chk.comment}"))
        enable = getattr(self.backend, "enable_trading", None)
        try:
            if enable:
                enable(True)
            res = self.backend.order_send(req)
        finally:
            if enable:
                enable(False)
        ok = res.retcode in RETCODE_DONE
        if ok:
            state = self.store.load()
            state.trades_today += 1
            state.sent_order_ids.append(coid)
            self.store.save(state)
        return self._finish(intent, GateResult("sent" if ok else "send_failed", decision, reqd, res.model_dump(),
                                               note=f"retcode {res.retcode} {res.comment}"))

    def _broker_loss_per_lot(self, intent: TradeIntent, tick) -> Optional[float]:  # type: ignore[no-untyped-def]
        """Ask the broker (read-only OrderCalcProfit) what 1 lot loses from entry to the stop."""
        if not intent.sl:
            return None
        entry = tick.ask if intent.direction == 1 else tick.bid
        try:
            p = self.backend.calc_profit(intent.symbol, ORDER_TYPE_BUY if intent.direction == 1 else ORDER_TYPE_SELL,
                                         1.0, entry, intent.sl)
        except (NotImplementedError, MT5Error) as exc:
            log.warning("calc_profit unavailable (%s); falling back to symbol tick value", exc)
            return None
        return -p if p < 0 else None

    def _real_guard(self, login: int, trade_mode: AccountMode) -> Optional[str]:
        s = self.settings
        if not s.real_trading_enabled:
            return "REAL_TRADING_ENABLED is false"
        if trade_mode != AccountMode.REAL:
            return f"mode=real but broker reports a {trade_mode.value} account"
        if s.real_trading_confirm_login is None or s.real_trading_confirm_login != login:
            return "account login does not match REAL_TRADING_CONFIRM_LOGIN"
        return None
