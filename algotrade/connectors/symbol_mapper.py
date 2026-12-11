"""Map canonical instrument names to whatever the connected broker calls them.

Discovery is purely from the broker's own symbol list: ``XAUUSD`` may be ``GOLD``,
``XAUUSDm``, ``XAUUSD.a`` or ``XAUUSD#``. Nothing is assumed about contract size, tick value
or lot step; those always come from ``symbol_info`` afterwards.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_ALIASES: dict[str, list[str]] = {
    "XAUUSD": ["XAUUSD", "GOLD", "XAUUSD.", "GOLDUSD"],
    "NAS100": ["NAS100", "US100", "USTEC", "NASDAQ100", "NDX100", "NQ100", "USTECH", "NASDAQ", "US100CASH",
               "NAS100CASH", "USTEC100"],
    "EURUSD": ["EURUSD"],
}
# Index CFDs marketed under several names are the same underlying.
CANONICAL_OF = {"USTEC": "NAS100", "US100": "NAS100"}


def _normalise(name: str) -> str:
    """Upper-case and strip common broker suffixes/prefixes: 'XAUUSD.a' -> 'XAUUSD', 'xauusdm' -> 'XAUUSD'."""
    n = name.strip().upper()
    n = re.sub(r"^[#._]+", "", n)
    n = re.split(r"[._#\-+!]", n, maxsplit=1)[0]
    for sfx in ("CASH", "ECN", "PRO", "RAW", "MICRO", "MINI", "SB"):
        if n.endswith(sfx) and len(n) > len(sfx) + 3:
            n = n[: -len(sfx)]
    # single lowercase-account suffixes like 'm', 'c', 'i' (Exness/XM style) after a 6-letter FX code
    if len(n) == 7 and n[-1] in "MCIZ" and n[:6].isalpha():
        n = n[:6]
    return n


@dataclass
class SymbolMatch:
    canonical: str
    broker_symbol: str
    score: int  # lower is better
    reason: str


def discover(broker_symbols: list[str], aliases: dict[str, list[str]] | None = None,
             overrides: dict[str, str] | None = None) -> dict[str, list[SymbolMatch]]:
    """Return candidate broker symbols for each canonical name, best first.

    ``overrides`` (canonical -> exact broker symbol) wins outright, so a user can pin a choice.
    """
    aliases = aliases or DEFAULT_ALIASES
    overrides = overrides or {}
    result: dict[str, list[SymbolMatch]] = {}
    for canonical, names in aliases.items():
        matches: list[SymbolMatch] = []
        if canonical in overrides:
            if overrides[canonical] in broker_symbols:
                result[canonical] = [SymbolMatch(canonical, overrides[canonical], -1, "user override")]
                continue
        wanted = [a.upper().rstrip(".") for a in names]
        for sym in broker_symbols:
            if sym.upper() in wanted:
                matches.append(SymbolMatch(canonical, sym, wanted.index(sym.upper()), "exact alias"))
                continue
            core = _normalise(sym)
            if core in wanted:
                matches.append(SymbolMatch(canonical, sym, 100 + wanted.index(core), f"alias after suffix strip ({core})"))
        matches.sort(key=lambda m: (m.score, len(m.broker_symbol), m.broker_symbol))
        result[canonical] = matches
    return result


def resolve(broker_symbols: list[str], canonical: str, **kw) -> str | None:  # type: ignore[no-untyped-def]
    cands = discover(broker_symbols, **kw).get(canonical, [])
    return cands[0].broker_symbol if cands else None
