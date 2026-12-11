"""Advisory analysis agents (Phase 6).

Agents READ market data and the platform's own outputs and WRITE explanations. They cannot size,
send, modify or close orders: nothing in this package imports algotrade.execution or calls a
backend's order functions (enforced by tests/unit/test_agents.py). The final decision stays with the
deterministic strategy + risk engine.
"""
from .core import AgentReport, Explanation, explain_signal
from .narrator import narrate

__all__ = ["AgentReport", "Explanation", "explain_signal", "narrate"]
