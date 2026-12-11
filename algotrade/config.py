"""Settings loaded from environment variables / a local ``.env`` file (never committed).

Secrets are ``SecretStr`` so they never appear in logs or reprs. Nothing in this module
sends configuration anywhere.
"""
from __future__ import annotations

import ipaddress
from enum import Enum
from functools import lru_cache
from typing import Optional

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ExecutionMode(str, Enum):
    BACKTEST = "backtest"   # historical simulation only
    SHADOW = "shadow"       # live signals, never sends orders
    DEMO = "demo"           # sends orders, only to an account the broker reports as DEMO
    REAL = "real"           # disabled unless every real-trading guard below is satisfied


class BackendKind(str, Enum):
    BRIDGE = "bridge"
    NATIVE = "native"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True)

    mode: ExecutionMode = Field(default=ExecutionMode.SHADOW, alias="ALGOTRADE_MODE")
    backend: BackendKind = Field(default=BackendKind.BRIDGE, alias="MT5_BACKEND")

    # --- EA bridge (localhost, authenticated)
    bridge_host: str = Field(default="127.0.0.1", alias="BRIDGE_HOST")
    bridge_port: int = Field(default=8799, alias="BRIDGE_PORT")
    bridge_token: Optional[SecretStr] = Field(default=None, alias="BRIDGE_TOKEN")
    bridge_allow_non_loopback: bool = Field(default=False, alias="BRIDGE_ALLOW_NON_LOOPBACK")
    bridge_heartbeat_timeout_s: float = Field(default=10.0, alias="BRIDGE_HEARTBEAT_TIMEOUT_S")
    bridge_command_timeout_s: float = Field(default=20.0, alias="BRIDGE_COMMAND_TIMEOUT_S")

    # --- native MetaTrader5 package (Windows Python only)
    mt5_terminal_path: Optional[str] = Field(default=None, alias="MT5_TERMINAL_PATH")
    mt5_login: Optional[int] = Field(default=None, alias="MT5_LOGIN")
    mt5_password: Optional[SecretStr] = Field(default=None, alias="MT5_PASSWORD")
    mt5_server: Optional[str] = Field(default=None, alias="MT5_SERVER")

    # --- reconnection
    reconnect_max_attempts: int = Field(default=5, ge=1, le=50, alias="RECONNECT_MAX_ATTEMPTS")
    reconnect_base_delay_s: float = Field(default=1.0, gt=0, alias="RECONNECT_BASE_DELAY_S")
    reconnect_max_delay_s: float = Field(default=30.0, gt=0, alias="RECONNECT_MAX_DELAY_S")

    # --- real trading guards (all must hold; never switched automatically)
    real_trading_enabled: bool = Field(default=False, alias="REAL_TRADING_ENABLED")
    real_trading_confirm_login: Optional[int] = Field(default=None, alias="REAL_TRADING_CONFIRM_LOGIN")

    # --- instruments (canonical names; broker aliases are discovered). EURUSD is supported but off by default.
    symbols: str = Field(default="XAUUSD,NAS100", alias="ALGOTRADE_SYMBOLS")

    @property
    def symbol_list(self) -> tuple[str, ...]:
        return tuple(s.strip().upper() for s in self.symbols.split(",") if s.strip())

    # --- broker clock (see algotrade/connectors/server_clock.py)
    broker_clock: str = Field(default="live", alias="BROKER_CLOCK")

    # --- data
    data_dir: str = Field(default="data/market", alias="ALGOTRADE_DATA_DIR")
    history_years: float = Field(default=3.0, gt=0, alias="HISTORY_YEARS")

    @field_validator("bridge_token")
    @classmethod
    def _token_strength(cls, v: Optional[SecretStr]) -> Optional[SecretStr]:
        if v is not None and len(v.get_secret_value()) < 32:
            raise ValueError("BRIDGE_TOKEN must be at least 32 characters (python -m algotrade.cli gen-token)")
        return v

    @model_validator(mode="after")
    def _loopback_only(self) -> "Settings":
        if not self.bridge_allow_non_loopback and not _is_loopback(self.bridge_host):
            raise ValueError(
                f"BRIDGE_HOST={self.bridge_host!r} is not a loopback address. The bridge must stay on "
                "localhost; set BRIDGE_ALLOW_NON_LOOPBACK=true only behind a VPN/TLS you control.")
        return self

    def require_bridge_token(self) -> str:
        if self.bridge_token is None:
            raise RuntimeError("BRIDGE_TOKEN is not set. Generate one with: python -m algotrade.cli gen-token")
        return self.bridge_token.get_secret_value()


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
