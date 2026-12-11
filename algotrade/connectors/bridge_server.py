"""Authenticated, localhost-only HTTP bridge that the MQL5 EA polls.

Why the EA is the HTTP *client*: MQL5's ``WebRequest`` works reliably under Wine and needs
no inbound port on the terminal side. The EA calls ``/bridge/v1/poll`` every few hundred
milliseconds, receives queued commands, runs them inside the terminal and posts each
result to ``/bridge/v1/result``. Python callers block on a per-command event.

Security:
* binds to 127.0.0.1 by default and rejects non-loopback peers unless explicitly allowed;
* every request needs ``X-Bridge-Token`` (>= 32 chars, constant-time compare);
* there is no order endpoint for HTTP clients at all; orders can only be queued in-process
  by the execution engine, and the EA has its own independent trading gates.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from .base import MT5Error, MT5NotConnected
from .bridge_protocol import PROTOCOL_VERSION, Command, encode_batch

log = logging.getLogger("algotrade.bridge")

MAX_BATCH = 16
MAX_BODY_BYTES = 8 * 1024 * 1024


@dataclass
class _Pending:
    command: Command
    created: float = field(default_factory=time.monotonic)
    event: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None


class BridgeHub:
    """Thread-safe command queue + latest EA heartbeat snapshot."""

    def __init__(self, heartbeat_timeout_s: float = 10.0):
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self._lock = threading.Lock()
        self._queue: deque[_Pending] = deque()
        self._inflight: dict[str, _Pending] = {}
        self.last_heartbeat: float | None = None
        self.last_snapshot: dict[str, Any] = {}

    # ---- EA side
    def heartbeat(self, snapshot: dict[str, Any]) -> list[Command]:
        with self._lock:
            self.last_heartbeat = time.monotonic()
            self.last_snapshot = snapshot
            batch: list[Command] = []
            while self._queue and len(batch) < MAX_BATCH:
                p = self._queue.popleft()
                self._inflight[p.command.id] = p
                batch.append(p.command)
            return batch

    def deliver(self, command_id: str, result: dict[str, Any]) -> bool:
        with self._lock:
            p = self._inflight.pop(command_id, None)
        if p is None:
            log.warning("result for unknown/expired command %s", command_id)
            return False
        p.result = result
        p.event.set()
        return True

    # ---- Python side
    def ea_alive(self) -> bool:
        return self.last_heartbeat is not None and (time.monotonic() - self.last_heartbeat) < self.heartbeat_timeout_s

    def call(self, command: Command, timeout_s: float) -> Any:
        if not self.ea_alive():
            raise MT5NotConnected(
                "MT5BridgeEA has not polled recently. Is MT5 running with the EA attached, "
                "Algo Trading enabled and http://127.0.0.1:<port> in the WebRequest allow-list?")
        p = _Pending(command)
        with self._lock:
            self._queue.append(p)
        if not p.event.wait(timeout_s):
            with self._lock:
                self._inflight.pop(command.id, None)
                try:
                    self._queue.remove(p)
                except ValueError:
                    pass
            raise MT5NotConnected(f"bridge command {command.type} timed out after {timeout_s:.0f}s")
        res = p.result or {}
        if not res.get("ok", False):
            raise MT5Error(f"EA error for {command.type}: {res.get('error', 'unknown')}", res.get("code"))
        return res.get("data")

    def status(self) -> dict[str, Any]:
        age = None if self.last_heartbeat is None else round(time.monotonic() - self.last_heartbeat, 2)
        with self._lock:
            return {"ea_alive": self.ea_alive(), "heartbeat_age_s": age, "queued": len(self._queue),
                    "inflight": len(self._inflight), "protocol": PROTOCOL_VERSION,
                    "ea": {k: self.last_snapshot.get(k) for k in ("ea_version", "protocol", "allow_trading",
                                                                    "allow_real", "terminal_connected")}}


def create_app(hub: BridgeHub, token: str, allow_non_loopback: bool = False) -> FastAPI:
    if len(token) < 32:
        raise ValueError("bridge token must be at least 32 characters")
    app = FastAPI(title="AlgoTrade MT5 bridge", version=str(PROTOCOL_VERSION),
                  docs_url=None, redoc_url=None, openapi_url=None)

    def guard(request: Request) -> None:
        host = request.client.host if request.client else ""
        if not allow_non_loopback:
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    raise HTTPException(403, "loopback only")
            except ValueError:
                if host != "localhost":
                    raise HTTPException(403, "loopback only")
        supplied = request.headers.get("x-bridge-token", "")
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "bad token")

    async def _json(request: Request) -> dict[str, Any]:
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "body too large")
        try:
            # MQL5 may append a NUL terminator from StringToCharArray
            return json.loads(body.rstrip(b"\x00").decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise HTTPException(400, f"invalid json: {exc}") from exc

    @app.post("/bridge/v1/poll", response_class=PlainTextResponse, dependencies=[Depends(guard)])
    async def poll(request: Request) -> str:
        snapshot = await _json(request)
        if int(snapshot.get("protocol", -1)) != PROTOCOL_VERSION:
            raise HTTPException(426, f"EA protocol {snapshot.get('protocol')} != server {PROTOCOL_VERSION}")
        return encode_batch(hub.heartbeat(snapshot))

    @app.post("/bridge/v1/result", dependencies=[Depends(guard)])
    async def result(request: Request) -> dict[str, bool]:
        payload = await _json(request)
        cid = str(payload.get("id", ""))
        return {"accepted": hub.deliver(cid, payload)}

    @app.get("/bridge/v1/status", dependencies=[Depends(guard)])
    async def status() -> dict[str, Any]:
        return hub.status()

    return app


class BridgeServer:
    """Runs uvicorn in a daemon thread so scripts can use the bridge synchronously."""

    def __init__(self, hub: BridgeHub, token: str, host: str = "127.0.0.1", port: int = 8765,
                 allow_non_loopback: bool = False):
        import uvicorn

        self.hub = hub
        self.app = create_app(hub, token, allow_non_loopback)
        self._server = uvicorn.Server(uvicorn.Config(self.app, host=host, port=port, log_level="warning",
                                                     access_log=False))
        self._thread = threading.Thread(target=self._server.run, name="mt5-bridge", daemon=True)

    def start(self, wait_s: float = 5.0) -> None:
        self._thread.start()
        deadline = time.monotonic() + wait_s
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self._server.started:
            raise RuntimeError("bridge server failed to start (port in use?)")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)
