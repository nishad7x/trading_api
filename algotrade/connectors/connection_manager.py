"""Connection lifecycle: bounded-retry connect, health monitoring, reconnection.

Retries are bounded (``max_attempts``) with exponential backoff; when exhausted the state
becomes FAILED and callers get the last error. No retry ever turns into fake data.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .base import MT5Backend, MT5Error
from .models import AccountInfo, ConnectionState

log = logging.getLogger("algotrade.connection")


@dataclass
class ConnectionStatus:
    state: ConnectionState = ConnectionState.DISCONNECTED
    attempts: int = 0
    last_error: str | None = None
    last_ok: float | None = None
    account_login: int | None = None
    account_server: str | None = None
    history: list[tuple[float, str]] = field(default_factory=list)


class ConnectionManager:
    def __init__(self, backend: MT5Backend, max_attempts: int = 5, base_delay_s: float = 1.0,
                 max_delay_s: float = 30.0, sleep: Callable[[float], None] = time.sleep,
                 expected_login: int | None = None):
        self.backend = backend
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self._sleep = sleep
        self.expected_login = expected_login
        self.status = ConnectionStatus()
        self._monitor: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _set(self, state: ConnectionState, err: str | None = None) -> None:
        self.status.state = state
        self.status.last_error = err
        self.status.history.append((time.time(), state.value if err is None else f"{state.value}: {err}"))
        del self.status.history[:-50]
        log.info("mt5 connection -> %s%s", state.value, f" ({err})" if err else "")

    def connect(self) -> AccountInfo:
        """Connect with bounded retries; returns verified account info or raises the last error."""
        with self._lock:
            last: Exception | None = None
            for attempt in range(1, self.max_attempts + 1):
                self.status.attempts = attempt
                self._set(ConnectionState.CONNECTING)
                try:
                    self.backend.connect()
                    term = self.backend.terminal_info()
                    if not term.connected:
                        self._set(ConnectionState.TERMINAL_OFFLINE, "terminal not connected to broker server")
                        raise MT5Error("terminal is running but not connected to the broker")
                    acct = self.backend.account_info()
                    if self.expected_login is not None and acct.login != self.expected_login:
                        raise MT5Error(f"terminal is logged into {acct.login}, expected {self.expected_login}")
                    self.status.account_login, self.status.account_server = acct.login, acct.server
                    self.status.last_ok = time.time()
                    self._set(ConnectionState.CONNECTED)
                    return acct
                except MT5Error as exc:
                    last = exc
                    log.warning("connect attempt %d/%d failed: %s", attempt, self.max_attempts, exc)
                    if attempt < self.max_attempts:
                        self._sleep(min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1)))
            self._set(ConnectionState.FAILED, str(last))
            assert last is not None
            raise last

    def check(self) -> ConnectionState:
        """One health probe; reconnects (bounded) if the link dropped."""
        try:
            if self.backend.is_alive() and self.backend.terminal_info().connected:
                self.status.last_ok = time.time()
                if self.status.state != ConnectionState.CONNECTED:
                    self._set(ConnectionState.CONNECTED)
                return self.status.state
        except MT5Error as exc:
            log.warning("health probe failed: %s", exc)
        try:
            self.connect()
        except MT5Error:
            pass
        return self.status.state

    def start_monitor(self, interval_s: float = 5.0) -> None:
        def loop() -> None:
            while not self._stop.wait(interval_s):
                self.check()
        self._stop.clear()
        self._monitor = threading.Thread(target=loop, name="mt5-monitor", daemon=True)
        self._monitor.start()

    def stop_monitor(self) -> None:
        self._stop.set()
        if self._monitor:
            self._monitor.join(timeout=5)
