import pytest

from algotrade.connectors.base import MT5Error, MT5NotConnected
from algotrade.connectors.connection_manager import ConnectionManager
from algotrade.connectors.models import ConnectionState
from algotrade.connectors.mt5_bridge import BridgeBackend
from algotrade.connectors.bridge_server import BridgeHub, create_app
from tests.fakes import TOKEN, FakeEA


class Flaky(BridgeBackend):
    def __init__(self, hub, fail_times):
        super().__init__(hub, command_timeout_s=5, clock_rule="fixed:0")
        self.fail_times = fail_times
        self.calls = 0

    def connect(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise MT5NotConnected("EA not polling")
        super().connect()


def test_bounded_retries_then_success():
    hub = BridgeHub(5)
    sleeps = []
    with FakeEA(create_app(hub, TOKEN)):
        cm = ConnectionManager(Flaky(hub, 2), max_attempts=5, base_delay_s=1, sleep=sleeps.append)
        acct = cm.connect()
    assert acct.login == 5550001 and cm.status.state is ConnectionState.CONNECTED
    assert sleeps == [1, 2]


def test_retries_exhausted_is_failed_not_fake():
    hub = BridgeHub(5)
    sleeps = []
    cm = ConnectionManager(Flaky(hub, 99), max_attempts=3, base_delay_s=1, max_delay_s=1.5, sleep=sleeps.append)
    with pytest.raises(MT5NotConnected):
        cm.connect()
    assert cm.status.state is ConnectionState.FAILED and sleeps == [1, 1.5]


def test_wrong_account_rejected():
    hub = BridgeHub(5)
    with FakeEA(create_app(hub, TOKEN)):
        cm = ConnectionManager(Flaky(hub, 0), max_attempts=1, expected_login=123, sleep=lambda s: None)
        with pytest.raises(MT5Error, match="expected 123"):
            cm.connect()
