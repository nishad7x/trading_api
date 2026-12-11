"""Execution gate: the only code path that can call order_send."""
from .gate import ExecutionGate, GateResult

__all__ = ["ExecutionGate", "GateResult"]
