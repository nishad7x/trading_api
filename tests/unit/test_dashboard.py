"""Dashboard loaders (always) and a headless render of the Streamlit app (when streamlit is installed)."""
from __future__ import annotations

import json
import os

import pytest

from algotrade.dashboard import data as D


def _fixture(tmp_path):
    logs, state = tmp_path / "logs", tmp_path / "state"
    logs.mkdir()
    state.mkdir()
    intent = {"symbol": "XAUUSD", "direction": 1, "sl": 2395.0, "tp": 2410.0, "strategy": "donchian_breakout",
              "signal_time": "2026-12-14 09:15:00+00:00", "reason": "close broke 55-bar channel"}
    (logs / "signals.jsonl").write_text(
        json.dumps({"time": "2026-12-14T09:30:01+00:00", "event": "signal", "key": "XAUUSD:donchian_breakout:M15",
                    "bar": "2026-12-14 09:15:00+00:00", "status": "shadow", "note": "", "intent": intent,
                    "lots": 0.01, "risk_amount": 5.0, "paper_open": True}) + "\n" + '{"partial": ')
    (logs / "trades.jsonl").write_text("\n".join(json.dumps(
        {"key": "XAUUSD:donchian_breakout:M15", "net": n, "r_multiple": n / 5, "exit_time": f"2026-12-1{i + 4}T10:00:00Z"})
        for i, n in enumerate((10.0, -5.0, 7.5))))
    (logs / "decisions.jsonl").write_text(json.dumps(
        {"time": "t", "mode": "shadow", "intent": intent, "status": "rejected", "note": "x",
         "decision": {"failures": ["spread: 90 pts"], "checks": [{"name": "spread", "passed": False, "detail": "90"}]}}))
    (logs / "runner.pid").write_text(str(os.getpid()))
    return logs, state


def test_loaders(tmp_path):
    logs, state = _fixture(tmp_path)
    s = D.signals(str(logs))
    assert len(s) == 1 and s["direction"].iat[0] == "buy" and s["intent.strategy"].iat[0] == "donchian_breakout"
    t = D.paper_trades(str(logs))
    assert t["cum_net"].tolist() == [10.0, 5.0, 12.5]
    d = D.decisions(str(logs))
    assert d["failures"].iat[0] == "spread: 90 pts"
    assert D.runner_status(str(logs))["running"] is True
    (logs / "runner.pid").write_text("999999")
    assert D.runner_status(str(logs))["running"] is False
    ro = D.risk_overview(str(state))
    assert ro["limits"]["risk_pct"] == 0.5 and ro["state"]["kill_switch"] is False and ro["kill_file"] is None


def test_missing_files_are_empty_not_errors(tmp_path):
    assert D.signals(str(tmp_path)).empty and D.paper_trades(str(tmp_path)).empty
    assert D.research(str(tmp_path / "x.json")) == {} and D.data_quality(str(tmp_path / "x.json")).empty


def test_research_and_quality_shapes(tmp_path):
    rep = {"leaderboard": [{"symbol": "XAUUSD", "strategy": "s", "holdout_pf": 1.1}],
           "volume_ab": {"XAUUSD": {"A": {
               "with_volume": {"research": {"trades": 5, "profit_factor": 1.0}, "holdout": {"trades": 2, "profit_factor": None}},
               "without_volume": {"research": {"trades": 9, "profit_factor": 0.9}, "holdout": {"trades": 4, "profit_factor": 1.2}},
               "research_difference": {"ci95": [-1, 1]}, "holdout_difference": {"note": "too few"}}}}}
    assert len(D.leaderboard(rep)) == 1 and len(D.volume_ab(rep)) == 2
    q = tmp_path / "q.json"
    q.write_text(json.dumps({"symbols": {"XAUUSD": {"timeframes": {"M15": {
        "bars": 10, "first": "a", "last": "b", "duplicates": 0, "ohlc_violations": 0,
        "missing_bars": {"closed": 1, "missing": 2}, "spread_points": {"median": 12, "p95": 19},
        "real_volume_available": False}}}}}))
    row = D.data_quality(str(q)).iloc[0]
    assert row["in_session_missing"] == 2 and row["spread_median"] == 12


def test_app_renders_headless(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    from streamlit.testing.v1 import AppTest

    from algotrade.connectors.models import Timeframe
    from algotrade.market_data.store import BarStore
    from tests.unit.test_phase4 import random_walk
    logs, state = _fixture(tmp_path)
    BarStore(str(tmp_path / "market")).write("XAUUSD", Timeframe.M15, random_walk(800))
    monkeypatch.setenv("ALGOTRADE_SHADOW_LOG_DIR", str(logs))
    monkeypatch.setenv("ALGOTRADE_SHADOW_STATE_DIR", str(state))
    monkeypatch.setenv("ALGOTRADE_DATA_DIR", str(tmp_path / "market"))
    monkeypatch.setenv("ALGOTRADE_RESEARCH_JSON", str(tmp_path / "none.json"))
    import algotrade.dashboard as dash
    app = os.path.join(os.path.dirname(dash.__file__), "app.py")
    at = AppTest.from_file(app, default_timeout=60).run()
    assert not at.exception, at.exception
    assert any(m.label == "Signals logged" and m.value == "1" for m in at.metric)
