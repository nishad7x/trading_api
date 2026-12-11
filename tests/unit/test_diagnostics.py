from algotrade.connectors.bridge_server import BridgeHub, create_app
from algotrade.connectors.diagnostics import run_readonly_checks
from algotrade.connectors.mt5_bridge import BridgeBackend
from tests.fakes import TOKEN, FakeEA


def test_readonly_checks_never_send_orders():
    hub = BridgeHub(5)
    backend = BridgeBackend(hub, command_timeout_s=5, clock_rule="fixed:+120")
    with FakeEA(create_app(hub, TOKEN), total_bars=300) as ea:
        results = run_readonly_checks(backend)
    assert len(results) == 10
    assert {r.status for r in results} <= {"PASS", "WARN"}, [(r.step, r.status, r.detail) for r in results]
    assert not any(c.type == "order_send" for c in ea.received)
    resolved = results[4].data["resolved"]
    assert resolved == {"XAUUSD": "GOLD", "NAS100": "USTEC", "EURUSD": "EURUSDm"}
    assert "name" not in results[2].data  # account holder name kept out of reports


def test_stops_at_step_one_without_terminal():
    backend = BridgeBackend(BridgeHub(5), command_timeout_s=1, clock_rule="fixed:0")
    results = run_readonly_checks(backend)
    assert len(results) == 1 and results[0].status == "FAIL"
