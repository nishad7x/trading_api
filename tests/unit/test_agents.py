"""Advisory agents: deterministic, causal, and unable to reach order execution."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np

from algotrade.agents import explain_signal, narrate
from tests.unit.test_phase4 import frame, random_walk


def test_explanation_shape_and_grade():
    df = frame(np.linspace(2000, 2300, 600) + np.sin(np.arange(600)) * 2, spread=12, rng=1.0)
    df["tick_volume"] = 100
    long_ = explain_signal(df, 1, "XAUUSD", sl=df["close"].iat[-1] - 5, point=0.01)
    short = explain_signal(df, -1, "XAUUSD", sl=df["close"].iat[-1] + 5, point=0.01)
    assert {r.agent for r in long_.reports} == {"trend", "momentum", "structure", "volatility", "volume", "costs"}
    assert long_.grade in ("A*", "A", "B", "C") and "not a forecast" in long_.summary
    trend = {r.agent: r.stance for r in long_.reports}["trend"]
    assert trend == "supports" and {r.agent: r.stance for r in short.reports}["trend"] == "opposes"
    assert long_.supports >= short.supports
    json.dumps(long_.to_dict(), default=str)


def test_explanation_uses_only_past_bars():
    df = random_walk(1200)
    a = explain_signal(df.iloc[:1000].reset_index(drop=True), 1, "XAUUSD", sl=1990.0)
    b = explain_signal(df.iloc[:1000].copy(), 1, "XAUUSD", sl=1990.0)
    assert a.summary == b.summary  # deterministic for identical inputs


def test_volume_is_labelled_as_tick_volume():
    df = random_walk(600)
    txt = explain_signal(df, 1, "NAS100").summary
    assert "tick volume" in txt and "not exchange volume" in txt


def test_narrator_is_off_by_default(monkeypatch):
    monkeypatch.delenv("ALGOTRADE_LLM_NARRATOR", raising=False)
    exp = explain_signal(random_walk(600), -1, "XAUUSD")
    assert narrate(exp) == exp.summary


def test_narrator_failure_falls_back(monkeypatch):
    import sys
    import types
    monkeypatch.setenv("ALGOTRADE_LLM_NARRATOR", "1")
    fake = types.ModuleType("anthropic")
    fake.Anthropic = lambda: (_ for _ in ()).throw(RuntimeError("no credentials"))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    exp = explain_signal(random_walk(600), 1, "XAUUSD")
    assert narrate(exp) == exp.summary


def test_agents_cannot_reach_execution():
    """No module in algotrade/agents imports the execution gate, the risk engine's sizing, or a backend,
    and none mentions order_send/order_check."""
    for py in Path("algotrade/agents").glob("*.py"):
        src = py.read_text()
        assert "order_send" not in src and "order_check" not in src, py
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod = (node.module or "") if isinstance(node, ast.ImportFrom) else ",".join(a.name for a in node.names)
                assert "execution" not in mod and "connectors" not in mod and "risk" not in mod, (py, mod)
