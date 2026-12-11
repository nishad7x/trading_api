"""Optional LLM narrator: rewrites a deterministic Explanation as a short paragraph.

- Off unless ALGOTRADE_LLM_NARRATOR=1 and the ``anthropic`` package plus credentials are available.
- Input is ONLY the computed facts (no account numbers, no credentials, no positions).
- Output is display text. It is never parsed, never fed back into signals, sizing or orders.
- Any failure returns the deterministic summary unchanged.
"""
from __future__ import annotations

import json
import logging
import os

from .core import Explanation

log = logging.getLogger(__name__)

SYSTEM = ("You explain rule-based trading signals to the trader who runs the system. Use only the facts given. "
          "Write 3-5 plain sentences: what triggered the signal, which factors support it, which oppose it, and "
          "the main risk. Do not predict prices, do not recommend taking or skipping the trade, do not invent "
          "numbers, and say 'tick volume' rather than 'volume'.")


def narrate(exp: Explanation) -> str:
    if os.environ.get("ALGOTRADE_LLM_NARRATOR") != "1":
        return exp.summary
    try:
        import anthropic
    except ImportError:
        log.info("anthropic package not installed; using the deterministic summary")
        return exp.summary
    facts = {"symbol": exp.symbol, "direction": "buy" if exp.direction == 1 else "sell", "bar": exp.bar_time,
             "grade": exp.grade, "agents": [{"agent": r.agent, "stance": r.stance, "facts": r.facts}
                                            for r in exp.reports],
             "research": exp.research, "risk_status": (exp.risk or {}).get("status")}
    try:
        client = anthropic.Anthropic()
        resp = client.messages.create(
            model=os.environ.get("ALGOTRADE_LLM_MODEL", "claude-opus-5-5"),
            max_tokens=1024,
            output_config={"effort": "low"},
            system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(facts, default=str)}],
        )
        if resp.stop_reason == "refusal":
            return exp.summary
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        return text or exp.summary
    except Exception as exc:  # display-only: never let the narrator break the pipeline
        log.warning("narrator failed (%s); using the deterministic summary", exc)
        return exp.summary
