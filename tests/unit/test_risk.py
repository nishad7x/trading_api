"""Risk engine, persistent risk state, and the execution gate (with a stub backend; no MT5)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from algotrade.config import ExecutionMode, Settings
from algotrade.connectors.models import AccountInfo, AccountMode, OrderResult, Position, SymbolSpec, Tick
from algotrade.execution import ExecutionGate
from algotrade.execution.gate import magic_for
from algotrade.risk import RiskEngine, RiskLimits, RiskState, RiskStateStore, TradeIntent, load_limits
from tests.fakes import ACCOUNT, SPEC

NOW = datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc)  # Monday, London session


def spec(**kw):
    return SymbolSpec.model_validate({**SPEC, "name": "XAUUSD", **kw})


def account(**kw):
    return AccountInfo.model_validate({**ACCOUNT, "trade_mode": AccountMode.DEMO, "equity": 10_000.0, **kw})


def tick(bid=2400.0, ask=2400.2):
    return Tick(symbol="XAUUSD", time=NOW, time_msc=0, bid=bid, ask=ask)


def pos(magic, symbol="XAUUSD"):
    return Position(ticket=magic % 1000 + 1, symbol=symbol, type=0, volume=0.1, price_open=2390, sl=2380, tp=2420,
                    price_current=2400, profit=0, magic=magic)


def intent(direction=1, sl=2395.2, tp=2410.2, **kw):
    return TradeIntent("XAUUSD", direction, sl, tp, "donchian_breakout", "2026-12-14T09:15:00Z", "test", **kw)


ENGINE = RiskEngine(RiskLimits(), ("XAUUSD", "NAS100"))


def evaluate(it=None, acc=None, positions=(), st=None, tk=None, sp=None, now=NOW, limits=None, kill=None):
    eng = RiskEngine(limits, ("XAUUSD", "NAS100")) if limits else ENGINE
    return eng.evaluate(it or intent(), acc or account(), list(positions), sp or spec(), tk or tick(), now,
                        st if st is not None else RiskState(), kill_reason=kill)


def failed(d):
    return {c.name for c in d.checks if not c.passed}


# ------------------------------------------------------------------ sizing
def test_sizing_risks_at_most_the_configured_percent():
    d = evaluate()
    # stop 5.00 away = 500 ticks x $1 = $500 per lot; 0.5% of 10,000 = $50 -> 0.10 lots
    assert d.approved and d.lots == pytest.approx(0.10) and d.risk_amount == pytest.approx(50.0)
    assert d.entry_price == 2400.2


def test_sizing_rounds_down_and_rejects_when_min_lot_too_risky():
    d = evaluate(intent(sl=2393.2))  # 7.00 away -> 50/700 = 0.0714 -> 0.07
    assert d.lots == pytest.approx(0.07) and d.risk_pct <= 0.5
    d = evaluate(intent(sl=1400.0, tp=4400.2))  # $100,000 per lot; 0.01 lot = $1,000 = 10%
    assert not d.approved and "position_size" in failed(d)


def test_intent_can_lower_but_not_raise_risk():
    assert evaluate(intent(risk_pct=0.25)).lots == pytest.approx(0.05)
    assert evaluate(intent(risk_pct=5.0)).lots == pytest.approx(0.10)


def test_limits_cannot_exceed_hard_caps(tmp_path):
    with pytest.raises(ValueError):
        RiskLimits(risk_pct=2.0)
    p = tmp_path / "risk.yaml"
    p.write_text("risk_pct: 0.25\nallowed_sessions: [london]\n")
    lim = load_limits(str(p))
    assert lim.risk_pct == 0.25 and lim.allowed_sessions == ("london",)
    p.write_text("risk_per_trade: 0.25\n")
    with pytest.raises(ValueError, match="unknown"):
        load_limits(str(p))


def test_repo_risk_yaml_loads_with_spec_defaults():
    lim = load_limits("config/risk.yaml")
    assert (lim.risk_pct, lim.daily_loss_pct, lim.weekly_loss_pct, lim.max_drawdown_pct, lim.max_positions) == \
        (0.5, 2.0, 5.0, 10.0, 2)


# ------------------------------------------------------------------ geometry and market checks
@pytest.mark.parametrize("it,check", [
    (intent(sl=0.0), "stop_loss"),                     # no stop
    (intent(sl=2401.0), "stop_loss"),                  # stop above a buy entry
    (intent(sl=2400.15, tp=2401.0), "stop_loss"),      # inside the broker stop level (10 pts = 0.10)
    (intent(tp=2402.0), "take_profit"),                # reward:risk 0.36 < 1
    (intent(direction=-1, sl=2405.0, tp=2410.0), "take_profit"),  # target on the wrong side
])
def test_bad_stop_or_target_is_rejected(it, check):
    d = evaluate(it)
    assert not d.approved and check in failed(d) and d.lots == 0


def test_spread_session_news_and_symbol_filters():
    assert "spread" in failed(evaluate(tk=tick(2400.0, 2400.9)))  # 90 points > 40
    lim = RiskLimits(allowed_sessions=("new_york",), news_blackouts=(("2026-12-14T09:00:00Z", "2026-12-14T10:00:00Z"),))
    f = failed(evaluate(limits=lim))
    assert {"session", "news_blackout"} <= f
    assert "symbol_allowed" in failed(evaluate(TradeIntent("BTCUSD", 1, 2395.2, 2410.2, "x", "t")))
    assert "symbol_trade_mode" in failed(evaluate(sp=spec(trade_mode=3)))  # close-only
    assert "account_trading" in failed(evaluate(acc=account(trade_expert=False)))


# ------------------------------------------------------------------ account limits
def test_daily_weekly_and_drawdown_limits():
    st = RiskState()
    assert evaluate(st=st).approved  # sets day/week start = 10,000 and peak
    d = evaluate(acc=account(equity=9_790.0), st=st)
    assert "daily_loss" in failed(d) and "weekly_loss" not in failed(d)
    st2 = RiskState(day_key="2026-12-14", day_start_equity=9_700, week_key="2026-W51", week_start_equity=10_300,
                    peak_equity=10_300)
    assert failed(evaluate(acc=account(equity=9_750.0), st=st2)) >= {"weekly_loss"}
    st3 = RiskState(peak_equity=11_200)
    d = evaluate(acc=account(equity=10_000.0), st=st3)
    assert "max_drawdown" in failed(d) and st3.kill_switch and "manual reset" in st3.kill_reason
    # the kill switch stays on after equity recovers
    assert "kill_switch" in failed(evaluate(acc=account(equity=11_300.0), st=st3))


def test_new_day_resets_daily_figures_but_not_peak():
    st = RiskState()
    evaluate(st=st)
    st.trades_today, st.consecutive_losses = 10, 3
    assert {"trades_per_day", "loss_streak"} <= failed(evaluate(st=st))
    evaluate(st=st, now=NOW + timedelta(days=1), acc=account(equity=9_900.0))
    assert st.trades_today == 0 and st.day_start_equity == 9_900 and st.peak_equity == 10_000


def test_position_limits_count_only_platform_positions():
    mine = [pos(magic_for("a")), pos(magic_for("b"), "NAS100")]
    manual_and_other_ea = [pos(0), pos(12345), pos(0, "NAS100")]
    assert "max_positions" in failed(evaluate(positions=mine))
    assert evaluate(positions=manual_and_other_ea).approved
    assert "max_positions_per_symbol" in failed(evaluate(positions=[pos(magic_for("a"))]))


def test_external_kill_reason_trips_switch():
    st = RiskState()
    d = evaluate(st=st, kill="operator stop")
    assert not d.approved and st.kill_switch and st.kill_reason == "operator stop"


# ------------------------------------------------------------------ state store
def test_state_store_roundtrip_and_kill_file(tmp_path):
    store = RiskStateStore(str(tmp_path))
    st = store.load()
    st.roll(10_000, NOW)
    store.save(st)
    assert store.load().day_start_equity == 10_000
    store.kill_file.write_text("news")
    assert store.kill_file_reason() == "news"
    st.trip("news")
    store.reset_kill_switch(st)
    assert not store.load().kill_switch and store.kill_file_reason() is None


# ------------------------------------------------------------------ execution gate
class StubBackend:
    def __init__(self, acc=None, positions=(), check_retcode=0, send_retcode=10009, calc=None, sp=None):
        self.calc, self.sp = calc, sp
        self.acc, self.pos = acc or account(), list(positions)
        self.check_retcode, self.send_retcode = check_retcode, send_retcode
        self.sent, self.checked, self.trading = [], [], False

    def account_info(self):
        return self.acc

    def symbol_info(self, s):
        return self.sp or spec()

    def tick(self, s):
        return tick()

    def positions(self, symbol=None):
        return self.pos

    def calc_profit(self, symbol, order_type, volume, price_open, price_close):
        if self.calc is None:
            raise NotImplementedError
        d = 1 if order_type == 0 else -1
        return (price_close - price_open) * d * volume * self.calc

    def order_check(self, req):
        self.checked.append(req)
        return OrderResult(retcode=self.check_retcode, comment="check")

    def enable_trading(self, on):
        self.trading = on

    def order_send(self, req):
        assert self.trading, "order_send called without the execution gate enabling it"
        self.sent.append(req)
        return OrderResult(retcode=self.send_retcode, comment="done", order=1, deal=2, volume=req.volume, price=req.price)


def gate(tmp_path, mode, backend, approver=None, **settings):
    s = Settings(ALGOTRADE_MODE=mode, **settings)
    return ExecutionGate(backend, s, ENGINE, RiskStateStore(str(tmp_path / "state")),
                         str(tmp_path / "decisions.jsonl"), approver=approver, clock=lambda: NOW)


def test_shadow_mode_never_sends_and_logs(tmp_path):
    b = StubBackend()
    r = gate(tmp_path, "shadow", b).submit(intent())
    assert r.status == "shadow" and b.sent == [] and b.checked == []
    rec = json.loads((tmp_path / "decisions.jsonl").read_text().splitlines()[0])
    assert rec["status"] == "shadow" and rec["decision"]["approved"] and rec["request"]["volume"] == pytest.approx(0.1)


def test_demo_mode_sends_once_with_sl_magic_and_disables_trading_after(tmp_path):
    b = StubBackend()
    g = gate(tmp_path, "demo", b)
    r = g.submit(intent())
    assert r.status == "sent" and len(b.sent) == 1 and not b.trading
    req = b.sent[0]
    assert req.sl == 2395.2 and req.tp == 2410.2 and 70_000_000 <= req.magic <= 79_999_999 and req.type == 0
    assert g.submit(intent()).status == "duplicate" and len(b.sent) == 1
    assert RiskStateStore(str(tmp_path / "state")).load().trades_today == 1


def test_demo_mode_refuses_real_account(tmp_path):
    b = StubBackend(acc=account(trade_mode=AccountMode.REAL))
    r = gate(tmp_path, "demo", b).submit(intent())
    assert r.status == "refused" and b.sent == []


def test_rejected_and_check_failed_do_not_send(tmp_path):
    b = StubBackend()
    assert gate(tmp_path, "demo", b).submit(intent(sl=0.0)).status == "rejected"
    b2 = StubBackend(check_retcode=10019)  # no money
    assert gate(tmp_path / "x", "demo", b2).submit(intent()).status == "check_failed"
    assert b.sent == [] and b2.sent == []


def test_real_mode_needs_every_guard_and_manual_approval(tmp_path):
    real = account(trade_mode=AccountMode.REAL, login=777)
    b = StubBackend(acc=real)
    assert gate(tmp_path / "a", "real", b).submit(intent()).note == "REAL_TRADING_ENABLED is false"
    g = gate(tmp_path / "b", "real", b, REAL_TRADING_ENABLED=True, REAL_TRADING_CONFIRM_LOGIN=778)
    assert "does not match" in g.submit(intent()).note
    g = gate(tmp_path / "c", "real", b, REAL_TRADING_ENABLED=True, REAL_TRADING_CONFIRM_LOGIN=777)
    assert g.submit(intent()).note == "no manual approval for this order"
    g = gate(tmp_path / "d", "real", b, approver=lambda req, d: False, REAL_TRADING_ENABLED=True,
             REAL_TRADING_CONFIRM_LOGIN=777)
    assert g.submit(intent()).status == "refused" and b.sent == []
    demo_b = StubBackend()
    g = gate(tmp_path / "e", "real", demo_b, approver=lambda req, d: True, REAL_TRADING_ENABLED=True,
             REAL_TRADING_CONFIRM_LOGIN=ACCOUNT["login"])
    assert "demo account" in g.submit(intent()).note and demo_b.sent == []
    g = gate(tmp_path / "f", "real", b, approver=lambda req, d: True, REAL_TRADING_ENABLED=True,
             REAL_TRADING_CONFIRM_LOGIN=777)
    assert g.submit(intent()).status == "sent" and len(b.sent) == 1


def test_gate_module_has_no_modify_or_close_path():
    import inspect

    import algotrade.execution.gate as g
    src = inspect.getsource(g)
    assert "TRADE_ACTION_SLTP" not in src and "position=" not in src.replace("positions", "")


def test_tick_value_mismatch_blocks_trading():
    # contract 100 x tick 0.01 = 1.0 USD per tick per lot; a broker value of 0.1 would make sizes 10x too big
    d = evaluate(sp=spec(trade_tick_value=0.1, trade_tick_value_loss=0.1, trade_tick_value_profit=0.1))
    assert not d.approved and "tick_value" in failed(d)


def test_broker_calc_profit_overrides_a_wrong_tick_value(tmp_path):
    bad = spec(trade_tick_value=0.1, trade_tick_value_loss=0.1, trade_tick_value_profit=0.1)
    # without the broker calculation the mismatch blocks the trade
    assert gate(tmp_path / "a", "shadow", StubBackend(sp=bad)).submit(intent()).status == "rejected"
    # the broker books $100 per 1.00 per lot: stop 5.00 -> $500/lot -> 0.10 lots for $50
    r = gate(tmp_path / "b", "shadow", StubBackend(sp=bad, calc=100)).submit(intent())
    assert r.status == "shadow" and r.decision.lots == pytest.approx(0.10)
    # if the broker really booked $10 per 1.00, the size follows the broker: 1.00 lot for $50
    r = gate(tmp_path / "c", "shadow", StubBackend(sp=bad, calc=10)).submit(intent())
    assert r.decision.lots == pytest.approx(1.0)


def test_backtest_spec_corrects_inconsistent_tick_value():
    from algotrade.backtesting.engine import InstrumentSpec
    bad = spec(trade_tick_value=0.1, trade_tick_value_loss=0.1, trade_tick_value_profit=0.1)
    assert InstrumentSpec.from_symbol_spec(bad).tick_value == pytest.approx(1.0)
    assert InstrumentSpec.from_symbol_spec(spec()).tick_value == pytest.approx(1.0)
