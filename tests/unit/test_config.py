import pytest
from pydantic import ValidationError

from algotrade.config import ExecutionMode, Settings


def test_safe_defaults(monkeypatch):
    for k in ("ALGOTRADE_MODE", "REAL_TRADING_ENABLED", "BRIDGE_HOST"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=None)
    assert s.mode is ExecutionMode.SHADOW and s.real_trading_enabled is False
    assert s.bridge_host == "127.0.0.1" and s.history_years == 3.0
    assert s.symbol_list == ("XAUUSD", "NAS100")


def test_non_loopback_host_refused():
    with pytest.raises(ValidationError, match="loopback"):
        Settings(_env_file=None, BRIDGE_HOST="0.0.0.0")


def test_short_token_refused():
    with pytest.raises(ValidationError, match="32"):
        Settings(_env_file=None, BRIDGE_TOKEN="abc")


def test_secrets_not_in_repr():
    s = Settings(_env_file=None, BRIDGE_TOKEN="s" * 40, MT5_PASSWORD="hunter2-very-secret")
    assert "hunter2" not in repr(s) and "s" * 40 not in repr(s)


def test_missing_token_message():
    with pytest.raises(RuntimeError, match="gen-token"):
        Settings(_env_file=None).require_bridge_token()


def test_blank_values_in_env_are_ignored(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MT5_LOGIN=\nREAL_TRADING_CONFIRM_LOGIN=\nBRIDGE_PORT=8799\n")
    s = Settings(_env_file=str(env))
    assert s.mt5_login is None and s.real_trading_confirm_login is None and s.bridge_port == 8799
