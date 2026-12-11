"""Command line entry points.

    python -m algotrade.cli gen-token            # print a fresh BRIDGE_TOKEN for .env and the EA
    python -m algotrade.cli bridge               # run the bridge and show EA heartbeats
    python -m algotrade.cli check [--json FILE]  # read-only end-to-end MT5 checks (section 18, 1-10)
"""
from __future__ import annotations

import argparse
import json
import logging
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import BackendKind, get_settings
from .connectors.base import MT5Backend, MT5Error


def make_backend() -> MT5Backend:
    s = get_settings()
    if s.backend == BackendKind.NATIVE:
        from .connectors.mt5_native import NativeBackend
        return NativeBackend(s.mt5_terminal_path, s.broker_clock)
    from .connectors.mt5_bridge import BridgeBackend
    return BridgeBackend.from_settings(s)


def cmd_gen_token(_: argparse.Namespace) -> int:
    print(secrets.token_urlsafe(36))
    return 0


def _wait_for_ea(backend: MT5Backend, wait_s: float) -> bool:
    from .connectors.mt5_bridge import BridgeBackend
    if not isinstance(backend, BridgeBackend):
        return True
    assert backend.server is not None
    backend.server.start()
    s = get_settings()
    print(f"bridge listening on http://{s.bridge_host}:{s.bridge_port}  (waiting up to {wait_s:.0f}s for MT5BridgeEA)")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if backend.hub.ea_alive():
            print("EA heartbeat received.")
            return True
        time.sleep(0.25)
    print("No EA heartbeat. See docs/platform/MACOS_WINE_SETUP.md, section 'Troubleshooting'.")
    return False


def cmd_bridge(a: argparse.Namespace) -> int:
    backend = make_backend()
    if not _wait_for_ea(backend, a.wait):
        return 2
    from .connectors.mt5_bridge import BridgeBackend
    assert isinstance(backend, BridgeBackend)
    try:
        while True:
            print(json.dumps(backend.hub.status()))
            time.sleep(5)
    except KeyboardInterrupt:
        backend.shutdown()
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    from .connectors.diagnostics import as_dict, run_readonly_checks
    backend = make_backend()
    if not _wait_for_ea(backend, a.wait):
        return 2
    try:
        results = run_readonly_checks(backend, get_settings().symbol_list)
    finally:
        backend.shutdown()
    for r in results:
        print(f"[{r.status:4}] {r.step:<42} {r.detail}")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({"generated_utc": datetime.now(timezone.utc).isoformat(),
                                            "backend": backend.name, "results": as_dict(results)}, indent=2,
                                           default=str))
        print(f"report written to {a.json}")
    return 0 if all(r.status in ("PASS", "WARN") for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="algotrade")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-token").set_defaults(fn=cmd_gen_token)
    b = sub.add_parser("bridge")
    b.add_argument("--wait", type=float, default=120)
    b.set_defaults(fn=cmd_bridge)
    c = sub.add_parser("check")
    c.add_argument("--wait", type=float, default=60)
    c.add_argument("--json", default="reports/mt5_readonly_check.json")
    c.set_defaults(fn=cmd_check)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except MT5Error as exc:
        print(f"MT5 error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
