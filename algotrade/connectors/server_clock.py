"""Broker server time <-> UTC.

MT5 timestamps (bars, ticks, deals) are broker *server* wall-clock time encoded as if
they were UTC. The offset is not constant for most brokers: many follow New York DST so
that 17:00 New York is always 00:00 server time ("NY-close" servers, GMT+2/GMT+3).
Using today's offset for 3-year-old bars silently shifts half the history by an hour,
which breaks session logic (London/NY breakouts). So the rule is explicit and configurable:

* ``ny_close``      server = America/New_York + 7h  (most common for FX/CFD brokers)
* ``fixed:+120``    fixed offset in minutes
* ``tz:Europe/X``   server follows an IANA zone
* ``live``          constant offset measured by the EA (TimeTradeServer - TimeGMT); only
                    correct for recent data, flagged as such in diagnostics.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


class ServerClock:
    def __init__(self, rule: str = "live", live_offset_s: int | None = None):
        self.rule = rule
        self.live_offset_s = live_offset_s
        if rule.startswith("fixed:"):
            self._fixed = timedelta(minutes=int(rule.split(":", 1)[1]))
        elif rule.startswith("tz:"):
            self._zone = ZoneInfo(rule.split(":", 1)[1])
        elif rule not in ("ny_close", "live"):
            raise ValueError(f"unknown broker clock rule {rule!r}")

    def offset_at(self, utc: datetime) -> timedelta:
        """server_time - utc at a given UTC instant."""
        if self.rule == "ny_close":
            return utc.astimezone(NY).utcoffset() + timedelta(hours=7)
        if self.rule.startswith("fixed:"):
            return self._fixed
        if self.rule.startswith("tz:"):
            return utc.astimezone(self._zone).utcoffset()
        if self.live_offset_s is None:
            raise ValueError("live clock rule needs the EA/terminal offset; terminal not queried yet")
        return timedelta(seconds=self.live_offset_s)

    def to_utc(self, server_epoch_s: float) -> datetime:
        """Convert an MT5 'server epoch' (server wall clock as if UTC) to an aware UTC datetime."""
        naive_server = datetime.fromtimestamp(server_epoch_s, tz=timezone.utc).replace(tzinfo=None)
        if self.rule == "ny_close":
            ny_local = naive_server - timedelta(hours=7)
            return ny_local.replace(tzinfo=NY).astimezone(timezone.utc)
        if self.rule.startswith("tz:"):
            return naive_server.replace(tzinfo=self._zone).astimezone(timezone.utc)
        guess = naive_server.replace(tzinfo=timezone.utc)
        return guess - self.offset_at(guess)

    def to_server_epoch(self, utc: datetime) -> int:
        if utc.tzinfo is None:
            raise ValueError("naive datetime; pass an aware UTC datetime")
        utc = utc.astimezone(timezone.utc)
        return int((utc + self.offset_at(utc)).timestamp())
