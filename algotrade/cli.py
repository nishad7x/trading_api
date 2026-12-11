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
        from .backtesting.runner import save_spec
        for canonical, sym in _resolve_symbols(backend, s.symbol_list).items():
            backend.symbol_select(sym, True)
            save_spec(s.data_dir, backend.symbol_info(sym))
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


def cmd_backtest(a: argparse.Namespace) -> int:
    from .backtesting.engine import BacktestConfig
    from .backtesting.runner import cost_model_from_spec, load_spec, run_split, write_report
    from .connectors.models import Timeframe
    from .market_data.store import BarStore
    from .strategies import REGISTRY
    s = get_settings()
    store = BarStore(s.data_dir)
    names = sorted(REGISTRY) if a.strategy == ["all"] else a.strategy
    rows = []
    for sym in a.symbol:
        spec = load_spec(s.data_dir, sym)
        costs, notes = cost_model_from_spec(spec, a.commission, a.slippage, a.spread_mult)
        bars = store.read(sym, Timeframe(a.tf))
        if a.start:
            bars = bars[bars["time"] >= pd_ts(a.start)].reset_index(drop=True)
        if bars.empty:
            print(f"{sym}: no stored {a.tf} bars; run collect first")
            continue
        print(f"\n{sym} {a.tf}: {len(bars)} bars {bars['time'].iat[0]} .. {bars['time'].iat[-1]}  "
              f"commission/lot/side={a.commission} slippage={a.slippage}pts spread x{a.spread_mult}")
        for n in notes:
            print("  note:", n)
        print(f"  {'strategy':22} {'IS trades':>9} {'IS PF':>6} {'IS net':>9} {'IS DD%':>7} | "
              f"{'OOS trades':>10} {'OOS PF':>6} {'OOS net':>9} {'OOS DD%':>7}")
        for name in names:
            r = run_split(bars, REGISTRY[name](), spec, costs, BacktestConfig(initial_equity=a.equity, risk_pct=a.risk))
            r["symbol"], r["timeframe"], r["cost_notes"] = sym, a.tf, notes
            rows.append(r)
            i, o = r["in_sample"], r["holdout"]
            print(f"  {name:22} {i.get('total_trades', 0):>9} {str(i.get('profit_factor')):>6} "
                  f"{i.get('net_profit', 0):>9.0f} {i.get('max_drawdown_pct', 0):>7.1f} | {o.get('total_trades', 0):>10} "
                  f"{str(o.get('profit_factor')):>6} {o.get('net_profit', 0):>9.0f} {o.get('max_drawdown_pct', 0):>7.1f}")
    write_report(rows, a.json)
    print(f"\nreport written to {a.json}. Hold-out = last 30%, never used for tuning. Not a forecast of future results.")
    return 0


def cmd_research(a: argparse.Namespace) -> int:
    from .backtesting.engine import BacktestConfig, InstrumentSpec
    from .backtesting.runner import cost_model_from_spec, load_spec
    from .backtesting.validation import (_run, breakdown, leaderboard, monte_carlo, volume_ab_test, walk_forward)
    from .connectors.models import Timeframe
    from .market_data.store import BarStore
    from .regime import classify_regime
    from .strategies import REGISTRY
    import pandas as pd
    s = get_settings()
    store = BarStore(s.data_dir)
    names = sorted(REGISTRY) if a.strategy == ["all"] else a.strategy
    cfg = BacktestConfig(initial_equity=a.equity, risk_pct=a.risk)
    rows, ab = [], {}
    for sym in a.symbol:
        sspec = load_spec(s.data_dir, sym)
        spec = InstrumentSpec.from_symbol_spec(sspec)
        costs, notes = cost_model_from_spec(sspec, a.commission, a.slippage, 1.0)
        stress, _ = cost_model_from_spec(sspec, a.commission, a.slippage + 5, 2.0)
        bars = store.read(sym, Timeframe(a.tf))
        if bars.empty:
            print(f"{sym}: no stored {a.tf} bars; run collect first")
            continue
        regime = classify_regime(bars)
        split = int(len(bars) * (1 - a.holdout))
        print(f"\n{sym} {a.tf}: {len(bars)} bars, research {bars['time'].iat[0]:%Y-%m-%d}..{bars['time'].iat[split-1]:%Y-%m-%d}, "
              f"hold-out {bars['time'].iat[split]:%Y-%m-%d}..{bars['time'].iat[-1]:%Y-%m-%d}; "
              f"commission/lot/side={a.commission} slippage={a.slippage}pts")
        for n in notes:
            print("  note:", n)
        print(f"  {'strategy':20} {'grid':>4} {'WF trades':>9} {'WF PF':>6} {'WF eff':>6} {'stable':>6} | "
              f"{'HO trades':>9} {'HO PF':>6} {'HO net':>8} {'HO DD%':>7} {'stressPF':>8}")
        for name in names:
            r = walk_forward(bars, REGISTRY[name], spec, costs, cfg, holdout=a.holdout, folds=a.folds,
                             min_trades=a.min_trades)
            sig = REGISTRY[name](**r["final_params"]).generate(bars)
            _, sm = _run(bars, sig, split, len(bars), spec, stress, cfg)
            r["stress_holdout_pf"] = sm.get("profit_factor")
            oos_all = pd.concat([t for t in (r["walk_forward_trades"], r["holdout_trades"]) if not t.empty],
                                ignore_index=True) if not (r["walk_forward_trades"].empty and r["holdout_trades"].empty) \
                else pd.DataFrame()
            r["monte_carlo"] = monte_carlo(oos_all, a.equity)
            r["breakdown_out_of_sample"] = breakdown(oos_all, bars, regime)
            r["symbol"], r["timeframe"], r["cost_notes"] = sym, a.tf, notes
            rows.append(r)
            w, h = r["walk_forward_oos"], r["holdout"]
            print(f"  {name:20} {r['grid_size']:>4} {w['trades']:>9} {str(w['profit_factor']):>6} "
                  f"{str(r['walk_forward_efficiency']):>6} {r['params_stable']:>6} | {h.get('total_trades', 0):>9} "
                  f"{str(h.get('profit_factor')):>6} {h.get('net_profit', 0):>8.0f} {h.get('max_drawdown_pct', 0):>7.1f} "
                  f"{str(r['stress_holdout_pf']):>8}")
        ab[sym] = {g: volume_ab_test(bars, spec, costs, cfg, holdout=a.holdout, min_grade=g) for g in ("A*", "A", "B")}
        print("  A/B tick-volume filter in confluence (trades / PF):")
        for g, res in ab[sym].items():
            wv, nv = res["with_volume"], res["without_volume"]
            print(f"    min grade {g:2}: research with {wv['research']['trades']}/{wv['research']['profit_factor']} "
                  f"without {nv['research']['trades']}/{nv['research']['profit_factor']} | hold-out with "
                  f"{wv['holdout']['trades']}/{wv['holdout']['profit_factor']} without "
                  f"{nv['holdout']['trades']}/{nv['holdout']['profit_factor']} | hold-out diff "
                  f"{res['holdout_difference']}")
    board = leaderboard(rows)
    print(f"\nLeaderboard (ranked by hold-out PF; hold-out evaluated once with research-period params):")
    for b in board:
        print(f"  {b['symbol']:7} {b['strategy']:20} HO PF {str(b['holdout_pf']):>5} trades {b['holdout_trades']:>5} "
              f"WF PF {str(b['wf_oos_pf']):>5} stress {str(b['stress_holdout_pf']):>5} p={b['holdout_p_value']} "
              f"(need <={b['p_threshold']}) -> {b['verdict']}")
    Path(a.json).parent.mkdir(parents=True, exist_ok=True)
    clean = [{k: v for k, v in r.items() if not k.endswith("_trades")} for r in rows]
    Path(a.json).write_text(json.dumps({"leaderboard": board, "results": clean, "volume_ab": ab,
                                        "settings": vars(a) | {"fn": None}}, indent=2, default=str))
    print(f"\nreport written to {a.json}. Past results on one broker's data; not a forecast and not advice.")
    return 0


def cmd_risk_status(a: argparse.Namespace) -> int:
    from dataclasses import asdict
    from .risk import RiskStateStore, load_limits
    store = RiskStateStore(a.state_dir)
    print("limits:", json.dumps(asdict(load_limits(a.limits)), default=str))
    print("state: ", json.dumps(asdict(store.load())))
    print("kill file:", store.kill_file_reason() or "absent")
    return 0


def cmd_kill(a: argparse.Namespace) -> int:
    from .risk import RiskStateStore
    store = RiskStateStore(a.state_dir)
    if a.reset:
        store.reset_kill_switch(store.load())
        print("kill switch cleared by operator")
    else:
        store.dir.mkdir(parents=True, exist_ok=True)
        store.kill_file.write_text(a.reason)
        print(f"kill switch ON ({store.kill_file}): no new entries will pass the risk engine")
    return 0


def cmd_risk_dryrun(a: argparse.Namespace) -> int:
    """Evaluate a hypothetical trade against the LIVE account. Mode is forced to shadow: never sends."""
    from .config import ExecutionMode
    s = get_settings().model_copy(update={"mode": ExecutionMode.SHADOW})
    backend = make_backend()
    if not _wait_for_ea(backend, a.wait):
        return 2
    try:
        return _dryrun(a, s, backend)
    finally:
        backend.shutdown()


def _dryrun(a: argparse.Namespace, s, backend) -> int:  # type: ignore[no-untyped-def]
    from .execution import ExecutionGate
    from .risk import RiskEngine, RiskStateStore, TradeIntent, load_limits
    tick = backend.tick(a.symbol)
    spec = backend.symbol_info(a.symbol)
    entry = tick.ask if a.direction == "buy" else tick.bid
    d = 1 if a.direction == "buy" else -1
    sl = entry - d * a.sl_points * spec.point
    tp = entry + d * a.sl_points * a.rr * spec.point
    gate = ExecutionGate(backend, s, RiskEngine(load_limits(a.limits), s.symbol_list), RiskStateStore(a.state_dir),
                         audit_path="logs/decisions_dryrun.jsonl")
    r = gate.submit(TradeIntent(a.symbol, d, sl, tp, "dryrun", datetime.now(timezone.utc).isoformat(), "manual dry run"),
                    spec)
    print(f"status: {r.status}  (shadow: nothing sent)")
    for c in r.decision.checks if r.decision else []:
        print(f"  {'PASS' if c.passed else 'FAIL'}  {c.name:26} {c.detail}")
    if r.request:
        print("would send:", json.dumps({k: r.request[k] for k in ("symbol", "type", "volume", "price", "sl", "tp", "magic")}))
    return 0


def cmd_shadow(a: argparse.Namespace) -> int:
    """Phase 8 shadow trading. Orders are never sent (the gate is forced to shadow mode)."""
    from .live import ShadowRunner, load_watchlist
    s = get_settings()
    wl = load_watchlist(a.watchlist)
    backend = make_backend()
    if not _wait_for_ea(backend, a.wait):
        return 2
    print(f"SHADOW trading {len(wl)} watchlist items (nothing is ever sent): " + ", ".join(w.key for w in wl))
    runner = ShadowRunner(backend, s, wl, log_dir=a.log_dir, state_dir=a.state_dir, limits_path=a.limits)
    try:
        if a.once:
            for e in runner.step():
                print(json.dumps(e, default=str))
        else:
            runner.run(poll_s=a.poll)
    except KeyboardInterrupt:
        pass
    finally:
        backend.shutdown()
    return 0


def cmd_shadow_report(a: argparse.Namespace) -> int:
    from .live.shadow import shadow_report
    print(json.dumps(shadow_report(a.log_dir), indent=2))
    return 0


def cmd_dashboard(a: argparse.Namespace) -> int:
    """Start the read-only dashboard on localhost only."""
    import subprocess
    try:
        import streamlit  # noqa: F401
    except ImportError:
        print("streamlit is not installed: pip install -r requirements-dashboard.txt")
        return 2
    app = Path(__file__).parent / "dashboard" / "app.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.address", "127.0.0.1",
           "--server.port", str(a.port), "--server.headless", "true", "--browser.gatherUsageStats", "false"]
    print(f"dashboard on http://127.0.0.1:{a.port}  (read-only, localhost only; Ctrl+C to stop)")
    return subprocess.call(cmd)


def pd_ts(x: str):  # type: ignore[no-untyped-def]
    import pandas as pd
    return pd.Timestamp(x, tz="UTC")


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
    bt = sub.add_parser("backtest", help="run strategies on stored bars (in-sample vs hold-out)")
    bt.add_argument("--symbol", nargs="+", default=["XAUUSD", "NAS100"])
    bt.add_argument("--tf", default="M15")
    bt.add_argument("--strategy", nargs="+", default=["all"])
    bt.add_argument("--start", default=None)
    bt.add_argument("--equity", type=float, default=10_000)
    bt.add_argument("--risk", type=float, default=0.5, help="risk per trade, %% of equity")
    bt.add_argument("--commission", type=float, default=0.0, help="per lot per side, account currency")
    bt.add_argument("--slippage", type=float, default=0.0, help="points")
    bt.add_argument("--spread-mult", type=float, default=1.0)
    bt.add_argument("--json", default="reports/backtest.json")
    bt.set_defaults(fn=cmd_backtest)
    rs = sub.add_parser("research", help="walk-forward + hold-out + stress + Monte Carlo + volume A/B + leaderboard")
    rs.add_argument("--symbol", nargs="+", default=["XAUUSD", "NAS100"])
    rs.add_argument("--tf", default="M15")
    rs.add_argument("--strategy", nargs="+", default=["all"])
    rs.add_argument("--equity", type=float, default=10_000)
    rs.add_argument("--risk", type=float, default=0.5)
    rs.add_argument("--commission", type=float, default=0.0)
    rs.add_argument("--slippage", type=float, default=0.0)
    rs.add_argument("--holdout", type=float, default=0.3)
    rs.add_argument("--folds", type=int, default=4)
    rs.add_argument("--min-trades", type=int, default=30)
    rs.add_argument("--json", default="reports/research.json")
    rs.set_defaults(fn=cmd_research)
    sh = sub.add_parser("shadow", help="Phase 8: live signals -> risk engine -> paper fills; never sends orders")
    sh.add_argument("--watchlist", default="config/watchlist.yaml")
    sh.add_argument("--limits", default="config/risk.yaml")
    sh.add_argument("--log-dir", default="logs/shadow")
    sh.add_argument("--state-dir", default="data/state_shadow")
    sh.add_argument("--poll", type=float, default=20.0, help="seconds between checks for a new closed bar")
    sh.add_argument("--once", action="store_true")
    sh.add_argument("--wait", type=float, default=60)
    sh.set_defaults(fn=cmd_shadow)
    db = sub.add_parser("dashboard", help="read-only local dashboard (Streamlit, 127.0.0.1 only)")
    db.add_argument("--port", type=int, default=8501)
    db.set_defaults(fn=cmd_dashboard)
    sr = sub.add_parser("shadow-report", help="summarise shadow signals and paper trades")
    sr.add_argument("--log-dir", default="logs/shadow")
    sr.set_defaults(fn=cmd_shadow_report)
    for name, fn, hlp in (("risk-status", cmd_risk_status, "show risk limits and persisted risk state"),
                          ("kill", cmd_kill, "turn the kill switch on (or --reset to clear it)"),
                          ("risk-dryrun", cmd_risk_dryrun, "evaluate a hypothetical trade on the live account; never sends")):
        sp = sub.add_parser(name, help=hlp)
        sp.add_argument("--limits", default="config/risk.yaml")
        sp.add_argument("--state-dir", default="data/state")
        sp.set_defaults(fn=fn)
        if name == "kill":
            sp.add_argument("--reason", default="manual kill switch")
            sp.add_argument("--reset", action="store_true")
        if name == "risk-dryrun":
            sp.add_argument("--symbol", default="XAUUSD")
            sp.add_argument("--direction", choices=["buy", "sell"], default="buy")
            sp.add_argument("--sl-points", type=float, default=500)
            sp.add_argument("--rr", type=float, default=2.0)
            sp.add_argument("--wait", type=float, default=60)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except MT5Error as exc:
        print(f"MT5 error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
