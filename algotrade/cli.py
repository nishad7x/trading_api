"""Command line entry points.

    python -m algotrade.cli gen-token            # print a fresh BRIDGE_TOKEN for .env and the EA
    python -m algotrade.cli bridge               # run the bridge and show EA heartbeats
    python -m algotrade.cli check [--json FILE]  # read-only end-to-end MT5 checks (section 18, 1-10)
    python -m algotrade.cli collect [--tf M15 H1] [--years 3]   # download broker history to Parquet
    python -m algotrade.cli data-report          # quality checks + broker clock (DST) detection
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


def _resolve_symbols(backend: MT5Backend, canonical: tuple[str, ...]) -> dict[str, str]:
    from .connectors.symbol_mapper import discover
    found = discover(backend.symbols())
    out = {}
    for c in canonical:
        if found.get(c):
            out[c] = found[c][0].broker_symbol
        else:
            print(f"WARNING: no broker symbol found for {c}; skipped")
    return out


def cmd_collect(a: argparse.Namespace) -> int:
    from .connectors.models import Timeframe
    from .market_data.collector import collect
    from .market_data.store import BarStore
    s = get_settings()
    backend = make_backend()
    if not _wait_for_ea(backend, a.wait):
        return 2
    store = BarStore(s.data_dir)
    rc = 0
    try:
        backend.connect()
        for canonical, sym in _resolve_symbols(backend, s.symbol_list).items():
            backend.symbol_select(sym, True)
            for tf in [Timeframe(t) for t in a.tf]:
                r = collect(backend, store, sym, tf, years=a.years or s.history_years)
                print(f"{canonical:7} {sym:10} {tf.value:4} +{r.rows_fetched:>8} rows  stored "
                      f"{r.first_stored} .. {r.last_stored}  windows={r.windows}")
                for n in r.notes:
                    print(f"        note: {n}")
                for e in r.errors:
                    print(f"        ERROR: {e}")
                    rc = 1
    finally:
        backend.shutdown()
    return rc


def cmd_data_report(a: argparse.Namespace) -> int:
    from dataclasses import asdict

    from .connectors.models import Timeframe
    from .market_data.clock_detect import detect_clock_rule
    from .market_data.quality import check_bars
    from .market_data.store import BarStore
    s = get_settings()
    store = BarStore(s.data_dir)
    sessions: dict[str, dict] = {}
    names: dict[str, str] = {}
    backend = None
    if not a.offline:
        backend = make_backend()
        if not _wait_for_ea(backend, a.wait):
            return 2
        backend.connect()
        names = _resolve_symbols(backend, s.symbol_list)
        sessions = {sym: backend.symbol_info(sym).sessions_trade for sym in names.values()}
    else:
        names = {c: c for c in s.symbol_list}
    out: dict = {"generated_utc": datetime.now(timezone.utc).isoformat(), "broker_clock_setting": s.broker_clock,
                 "symbols": {}}
    try:
        for canonical, sym in names.items():
            entry: dict = {"broker_symbol": sym, "timeframes": {}}
            for tf in Timeframe:
                df = store.read(sym, tf)
                if df.empty:
                    continue
                rep = check_bars(df, sym, tf, sessions.get(sym))
                entry["timeframes"][tf.value] = asdict(rep)
                mb = rep.missing_bars
                print(f"{sym:10} {tf.value:4} bars={rep.bars:>8} {rep.first[:10]}..{rep.last[:10]} "
                      f"dup={rep.duplicates} ohlc_bad={rep.ohlc_violations} closed={mb.get('closed', 0)} "
                      f"in-session-missing={mb.get('missing', 0)} unknown={mb.get('unknown', 0)} "
                      f"spread(med/p95)={rep.spread_points.get('median')}/{rep.spread_points.get('p95')} "
                      f"real_volume={'yes' if rep.real_volume_available else 'no (tick volume only)'}")
            h1 = store.read(sym, Timeframe.H1)
            if not h1.empty:
                entry["clock_detection"] = detect_clock_rule(h1["server_epoch"].to_numpy())
                cd = entry["clock_detection"]
                print(f"{sym:10} broker clock suggestion: {cd['suggestion']}  ({cd['reason']})")
            out["symbols"][canonical] = entry
    finally:
        if backend is not None:
            backend.shutdown()
    Path(a.json).parent.mkdir(parents=True, exist_ok=True)
    Path(a.json).write_text(json.dumps(out, indent=2, default=str))
    print(f"report written to {a.json}")
    return 0


def cmd_renormalize(a: argparse.Namespace) -> int:
    from .connectors.server_clock import ServerClock
    from .market_data.store import BarStore
    s = get_settings()
    if s.broker_clock == "live":
        print("BROKER_CLOCK=live has no fixed rule; set e.g. BROKER_CLOCK=tz:Europe/Athens in .env first")
        return 2
    clock = ServerClock(s.broker_clock)
    store = BarStore(s.data_dir)
    for sym, tf in store.series():
        n = store.renormalize(sym, tf, clock.to_utc)
        print(f"{sym:10} {tf.value:4} {n:>8} bars re-timed with BROKER_CLOCK={s.broker_clock}")
    return 0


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
    co = sub.add_parser("collect")
    co.add_argument("--tf", nargs="+", default=["M1", "M5", "M15", "M30", "H1", "H4", "D1"])
    co.add_argument("--years", type=float, default=None)
    co.add_argument("--wait", type=float, default=60)
    co.set_defaults(fn=cmd_collect)
    dr = sub.add_parser("data-report")
    dr.add_argument("--offline", action="store_true", help="skip MT5 (no session info, gaps 'unknown')")
    dr.add_argument("--wait", type=float, default=60)
    dr.add_argument("--json", default="reports/data_quality.json")
    dr.set_defaults(fn=cmd_data_report)
    sub.add_parser("renormalize", help="recompute UTC times from raw server time after changing BROKER_CLOCK"
                   ).set_defaults(fn=cmd_renormalize)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except MT5Error as exc:
        print(f"MT5 error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
