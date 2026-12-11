"""Read-only end-to-end checks against a real terminal (spec section 18, steps 1-10).

Every result comes from the terminal. A step that cannot run is reported as FAILED or
SKIPPED with the reason; nothing is filled in.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .base import MT5Backend, MT5Error
from .models import OrderRequest, Timeframe
from .symbol_mapper import discover

TRADE_ACTION_DEAL = 1
ORDER_TYPE_BUY = 0
ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2


@dataclass
class CheckResult:
    step: str
    status: str  # PASS | FAIL | WARN | SKIP
    detail: str
    data: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0


def _run(name: str, fn: Callable[[], tuple[str, str, dict[str, Any]]]) -> CheckResult:
    t0 = time.perf_counter()
    try:
        status, detail, data = fn()
    except MT5Error as exc:
        status, detail, data = "FAIL", str(exc), {}
    return CheckResult(name, status, detail, data, round((time.perf_counter() - t0) * 1000, 1))


def pick_filling(filling_flags: int) -> int:
    if filling_flags & 1:
        return ORDER_FILLING_FOK
    if filling_flags & 2:
        return ORDER_FILLING_IOC
    return ORDER_FILLING_RETURN


def run_readonly_checks(backend: MT5Backend, canonical: tuple[str, ...] = ("XAUUSD", "NAS100", "EURUSD"),
                        bars: int = 200, stale_after_s: float = 120.0) -> list[CheckResult]:
    out: list[CheckResult] = []
    ctx: dict[str, Any] = {}

    def s1():
        backend.connect()
        return "PASS", f"{backend.name} backend reached a running terminal", {}
    out.append(_run("1. detect running MT5 terminal", s1))
    if out[-1].status == "FAIL":
        return out

    def s2():
        t = backend.terminal_info()
        ctx["term"] = t
        st = "PASS" if t.connected else "FAIL"
        return st, (f"terminal build {t.build}, broker link {'up' if t.connected else 'DOWN'}, "
                    f"algo trading {'on' if t.trade_allowed else 'off'}"), t.model_dump()
    out.append(_run("2. establish connection", s2))

    def s3():
        a = backend.account_info()
        ctx["acct"] = a
        d = a.model_dump(mode="json")
        d.pop("name", None)  # keep the holder's name out of reports
        return "PASS", (f"{a.company} / {a.server}, {a.currency}, leverage 1:{a.leverage}, balance {a.balance:.2f}, "
                        f"equity {a.equity:.2f}, free margin {a.margin_free:.2f}"), d
    out.append(_run("3. retrieve account information", s3))

    def s4():
        a = ctx.get("acct")
        if a is None:
            return "SKIP", "no account info", {}
        msg = f"trade_mode={a.trade_mode.value}, {'hedging' if a.is_hedging else 'netting'}"
        msg += f", account trading {'allowed' if a.trade_allowed else 'NOT allowed'}"
        msg += f", EA trading {'allowed' if a.trade_expert else 'NOT allowed'}"
        return ("PASS" if a.is_demo else "WARN"), msg + ("" if a.is_demo else "  <- NOT a demo account"), {}
    out.append(_run("4. verify account type", s4))

    def s5():
        names = backend.symbols()
        found = discover(names)
        ctx["resolved"] = {c: (m[0].broker_symbol if m else None) for c, m in found.items() if c in canonical}
        missing = [c for c, s in ctx["resolved"].items() if s is None]
        data = {"broker_symbol_count": len(names), "resolved": ctx["resolved"],
                "candidates": {c: [m.broker_symbol for m in ms[:5]] for c, ms in found.items()}}
        return ("WARN" if missing else "PASS"), f"{len(names)} broker symbols; resolved {ctx['resolved']}", data
    out.append(_run("5. discover broker symbols", s5))

    resolved = [s for s in ctx.get("resolved", {}).values() if s]

    def s6():
        info = {}
        for sym in resolved:
            backend.symbol_select(sym, True)
            b = backend.rates(sym, Timeframe.M15, 0, bars)
            if not b:
                info[sym] = "no bars"
                continue
            info[sym] = {"bars": len(b), "first": b[0].time.isoformat(), "last_forming": b[-1].time.isoformat(),
                         "real_volume_available": any(x.real_volume > 0 for x in b)}
        bad = [k for k, v in info.items() if not isinstance(v, dict)]
        return ("FAIL" if bad or not info else "PASS"), f"M15 bars: {info}", info
    out.append(_run("6. retrieve recent M15 candles", s6))

    def s7():
        now = datetime.now(timezone.utc)
        info, stale = {}, []
        for sym in resolved:
            t = backend.tick(sym)
            age = (now - t.time).total_seconds()
            info[sym] = {"bid": t.bid, "ask": t.ask, "spread": round(t.ask - t.bid, 10), "age_s": round(age, 1)}
            if age > stale_after_s:
                stale.append(sym)
        msg = f"ticks: {info}" + (f"; stale (market closed?): {stale}" if stale else "")
        return ("WARN" if stale else "PASS"), msg, info
    out.append(_run("7. retrieve latest bid/ask", s7))

    def s8():
        pos, ords = backend.positions(), backend.orders()
        return "PASS", f"{len(pos)} open positions, {len(ords)} pending orders (read only, untouched)", {
            "positions": [p.model_dump(mode="json") for p in pos], "orders": [o.model_dump(mode="json") for o in ords]}
    out.append(_run("8. retrieve existing positions", s8))

    def s9():
        specs, problems = {}, []
        for sym in resolved:
            s = backend.symbol_info(sym)
            ctx.setdefault("specs", {})[sym] = s
            specs[sym] = {k: getattr(s, k) for k in (
                "digits", "point", "trade_tick_size", "trade_tick_value", "trade_contract_size", "volume_min",
                "volume_max", "volume_step", "trade_stops_level", "trade_freeze_level", "trade_mode",
                "trade_exemode", "filling_mode", "spread", "currency_profit")}
            if s.trade_tick_size <= 0 or s.trade_tick_value <= 0 or s.volume_step <= 0 or s.volume_min <= 0:
                problems.append(f"{sym}: zero tick size/value or lot step (symbol not synced?)")
            if not s.trading_enabled:
                problems.append(f"{sym}: trade_mode={s.trade_mode} (not full trading)")
        return ("WARN" if problems else "PASS"), "; ".join(problems) or "specs look sane", specs
    out.append(_run("9. validate symbol specifications", s9))

    def s10():
        res = {}
        for sym, spec in ctx.get("specs", {}).items():
            t = backend.tick(sym)
            dist = max(spec.trade_stops_level * spec.point * 3, (t.ask - t.bid) * 10, spec.point * 100)
            req = OrderRequest(action=TRADE_ACTION_DEAL, symbol=sym, volume=spec.volume_min, type=ORDER_TYPE_BUY,
                               price=t.ask, sl=round(t.ask - dist, spec.digits), tp=round(t.ask + dist, spec.digits),
                               deviation=20, magic=0, comment="readonly-check", type_filling=pick_filling(spec.filling_mode))
            r = backend.order_check(req)
            res[sym] = {"retcode": r.retcode, "comment": r.comment, "margin": r.raw.get("margin")}
        ok = res and all(v["retcode"] == 0 for v in res.values())
        return ("PASS" if ok else "WARN"), f"order_check (NOT sent): {res}", res
    out.append(_run("10. order validation without execution", s10))
    return out


def as_dict(results: list[CheckResult]) -> list[dict[str, Any]]:
    return [asdict(r) for r in results]
