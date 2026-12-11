"""Wire protocol between ``MT5BridgeEA.mq5`` and the Python bridge server.

Direction EA -> Python: JSON bodies (easy to build in MQL5).
Direction Python -> EA: one command per line, ``id<TAB>type<TAB>k=v&k=v`` (easy to parse in
MQL5 without a JSON library). Parameter values are restricted to a safe character set, so
no escaping is needed and nothing can inject an extra command or field.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

PROTOCOL_VERSION = 1

# Commands the EA understands. Anything else is rejected before it is queued.
READ_COMMANDS = frozenset({
    "terminal_info", "account_info", "symbols", "symbol_info", "symbol_select", "tick",
    "rates", "rates_range", "ticks_range", "positions", "orders", "history_deals", "order_check",
    "calc_profit",
})
TRADE_COMMANDS = frozenset({"order_send"})
ALL_COMMANDS = READ_COMMANDS | TRADE_COMMANDS

_KEY = re.compile(r"^[a-z_]{1,32}$")
_VALUE = re.compile(r"^[A-Za-z0-9._#\-+:@ ]{0,64}$")


class ProtocolError(ValueError):
    pass


@dataclass
class Command:
    type: str
    params: dict[str, str] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])

    def __post_init__(self) -> None:
        if self.type not in ALL_COMMANDS:
            raise ProtocolError(f"unknown command {self.type!r}")
        clean: dict[str, str] = {}
        for k, v in self.params.items():
            sv = _fmt(v)
            if not _KEY.match(k):
                raise ProtocolError(f"bad parameter name {k!r}")
            if not _VALUE.match(sv):
                raise ProtocolError(f"parameter {k}={sv!r} contains characters the bridge does not allow")
            clean[k] = sv
        self.params = clean

    def encode(self) -> str:
        args = "&".join(f"{k}={v}" for k, v in self.params.items())
        return f"{self.id}\t{self.type}\t{args}"

    @classmethod
    def decode(cls, line: str) -> "Command":
        parts = line.split("\t")
        if len(parts) != 3:
            raise ProtocolError(f"malformed command line {line!r}")
        cid, ctype, args = parts
        params = dict(kv.split("=", 1) for kv in args.split("&") if kv) if args else {}
        return cls(type=ctype, params=params, id=cid)


def _fmt(v: object) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def encode_batch(commands: list[Command]) -> str:
    return "".join(c.encode() + "\n" for c in commands)
