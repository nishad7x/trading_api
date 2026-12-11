"""Infer how the broker's server clock handles daylight saving, from its own H1 history.

FX/metal CFD weeks open at a fixed New York time (Sunday 17:00 NY). If the server clock
follows US DST (e.g. "NY close" servers, GMT+2/+3), the week's first bar has the SAME
server time-of-week in summer and winter. If the server uses a fixed offset, it shifts by
one hour when the US changes clocks. We only suggest a rule; the person confirms it.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

NY = ZoneInfo("America/New_York")
EU = ZoneInfo("Europe/Athens")  # EU DST rule (last Sunday Mar/Oct); +2/+3 like most MT5 servers
WEEK = 7 * 86400


def _us_dst(epoch: int) -> bool:
    d = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return bool(d.astimezone(NY).dst())


def _eu_dst(epoch: int) -> bool:
    return bool(datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(EU).dst())


def weekly_opens(server_epochs: np.ndarray, min_gap_s: int = 24 * 3600) -> np.ndarray:
    ep = np.sort(np.asarray(server_epochs, dtype=np.int64))
    if len(ep) < 2:
        return ep[:0]
    idx = np.nonzero(np.diff(ep) >= min_gap_s)[0] + 1
    return ep[idx]


def detect_clock_rule(h1_server_epochs: np.ndarray) -> dict[str, Any]:
    opens = weekly_opens(h1_server_epochs)
    # seconds since Sunday 00:00 server time
    tow = ((opens // 86400 + 4) % 7) * 86400 + opens % 86400
    summer = Counter(int(t) for o, t in zip(opens, tow) if _us_dst(int(o)))
    winter = Counter(int(t) for o, t in zip(opens, tow) if not _us_dst(int(o)))
    out: dict[str, Any] = {"weeks_summer": sum(summer.values()), "weeks_winter": sum(winter.values()),
                           "open_tow_summer": summer.most_common(3), "open_tow_winter": winter.most_common(3)}
    if not summer or not winter:
        out.update(suggestion=None, reason="need H1 history spanning both US summer and winter time")
        return out
    s, w = summer.most_common(1)[0][0], winter.most_common(1)[0][0]
    if s == w:
        # US and EU switch on different weeks (2-3 weeks in Mar, 1 week Oct/Nov); those weeks separate
        # "follows US DST" (ny_close) from "follows EU DST" (e.g. EET servers)
        gap = Counter(int(t) for o, t in zip(opens, tow) if _us_dst(int(o)) != _eu_dst(int(o)))
        out["open_tow_us_eu_gap_weeks"] = gap.most_common(3)
        if gap and gap.most_common(1)[0][0] != s:
            out.update(suggestion="tz:Europe/Athens",
                       reason="constant open except in weeks when US and EU DST differ: server follows EU DST")
        elif gap:
            out.update(suggestion="ny_close",
                       reason="week opens at the same server time all year, including US/EU DST gap weeks")
        else:
            out.update(suggestion="ny_close or tz:Europe/Athens",
                       reason="constant open in summer and winter, but no US/EU DST gap weeks in the data to tell "
                              "the two apart")
    elif w - s == 3600:
        out.update(suggestion="fixed",
                   reason="week opens one server-hour earlier in US summer: server offset does not follow US DST; "
                          "use fixed:+<minutes> with the offset reported by the EA (or tz:<zone> if it follows EU DST)")
    else:
        out.update(suggestion=None, reason=f"inconclusive (summer {s}s vs winter {w}s time-of-week)")
    return out
