"""Read-only checks against YOUR running MT5 terminal.

Skipped unless MT5_LIVE=1. Requires the bridge EA attached (or MT5_BACKEND=native under
Windows Python). Places no orders.

    MT5_LIVE=1 pytest tests/integration -s
"""
import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("MT5_LIVE") != "1", reason="set MT5_LIVE=1 to run against a real terminal")


def test_readonly_end_to_end():
    from algotrade.cli import _wait_for_ea, make_backend
    from algotrade.connectors.diagnostics import run_readonly_checks

    backend = make_backend()
    try:
        assert _wait_for_ea(backend, 60), "EA never polled the bridge"
        from algotrade.config import get_settings
        results = run_readonly_checks(backend, get_settings().symbol_list)
    finally:
        backend.shutdown()
    for r in results:
        print(f"[{r.status}] {r.step}: {r.detail}")
    assert all(r.status in ("PASS", "WARN") for r in results)
