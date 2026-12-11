# MT5 integration on macOS + Wine: decision record

**Decision:** primary integration is an **MQL5 Expert Advisor bridge** (`mql5/MT5BridgeEA.mq5`) that polls an
**authenticated, localhost-only Python server** (`algotrade/connectors/bridge_server.py`). The official
`MetaTrader5` Python package is supported as a secondary backend (`MT5_BACKEND=native`) for anyone running
Windows Python inside the same Wine prefix, or on Windows / a Windows VPS.

Status: **designed and unit-tested; not yet verified against a live terminal.** Live verification is
`python -m algotrade.cli check` on the Mac (see `MACOS_WINE_SETUP.md`).

## Options evaluated

| # | Approach | Works from native macOS Python? | Reliability under Wine | Setup effort | Verdict |
|---|---|---|---|---|---|
| 1 | `MetaTrader5` package in native macOS Python | **No.** PyPI ships Windows wheels only, and the package talks to `terminal64.exe` over Windows IPC. | n/a | n/a | Rejected |
| 2 | Windows Python inside the same Wine prefix + `MetaTrader5` package | Only by running every Python process under Wine | Works for many users, but fragile: Wine/Python version pairing, numpy wheels, IPC timeouts after Wine updates, no macOS tooling (DuckDB, Streamlit) in the same process | High | **Fallback** (`native` backend) |
| 2b | Same, plus an RPC shim (e.g. `mt5linux`/RPyC) to reach it from macOS Python | Yes | Same fragility as 2, plus a third-party binary server you have to trust | High | Not adopted (supply-chain and maintenance risk); the `native` backend can be wrapped later if wanted |
| 3 | **MQL5 EA bridge → localhost Python** | **Yes** | Uses only `WebRequest`, a standard MQL5 function that the Mac build supports; no Windows Python needed; survives Python restarts | Low: copy one `.mq5`, allow one URL | **Chosen** |
| 4 | Windows VPS with MT5 + `MetaTrader5` package | Yes (remote) | Most robust for 24/5 running | Cost and a network hop; must not expose an unauthenticated port | Optional later, same `native` backend |

## Why the EA is the HTTP client

* `WebRequest` is outbound-only, so MT5 opens no listening port and nothing on the network can reach the
  terminal directly.
* Wine maps Windows sockets to macOS loopback, so `http://127.0.0.1:8765` reaches the Python process.
* `WebRequest` needs the URL in *Tools → Options → Expert Advisors → Allow WebRequest for listed URL*. This
  allow-list is an extra guard.
* Polling (250 ms default) adds well under a second of latency. That is fine for M15 decisions, but this is
  not a tick-scalping transport.

## Security model

| Layer | Control |
|---|---|
| Network | Server binds `127.0.0.1`. Settings refuse a non-loopback host unless `BRIDGE_ALLOW_NON_LOOPBACK=true`, and the server returns 403 to non-loopback peers |
| Auth | `X-Bridge-Token` shared secret, at least 32 chars, constant-time compare. The same value goes in `.env` and the EA input |
| Surface | Only `/bridge/v1/poll`, `/bridge/v1/result`, `/bridge/v1/status`. No docs or OpenAPI. **No HTTP endpoint accepts orders**: orders can only be queued in-process by the execution engine |
| Protocol | Fixed command whitelist. Parameter keys and values are limited to a safe character set, so a symbol string cannot inject a second command |
| Python gate | `order_send` raises `TradingDisabled` until the execution engine enables it after its mode, account-type and risk checks (Phase 5) |
| EA gate (independent) | `AllowTrading=false` by default. With `AllowRealAccount=false`, `order_send` is refused unless the account is `ACCOUNT_TRADE_MODE_DEMO`. Orders and modifications are allowed only for magic numbers in `[MagicMin, MagicMax]`, and positions or orders owned by a human or another EA are refused |
| Credentials | The bridge never logs in, so you log in inside MT5. The native backend reads `MT5_LOGIN/PASSWORD/SERVER` from env as `SecretStr`. Nothing is ever sent to an LLM |

## Known limitations (honest list)

* The EA could not be compiled in the cloud environment where it was written. The first compile happens in
  your MetaEditor. Any compile error is a bug to fix, not something to work around.
* The `live` broker clock uses today's offset for all history. For multi-year history, set `BROKER_CLOCK`
  (most GMT+2/+3 brokers are `ny_close`). See `algotrade/connectors/server_clock.py`.
* Tick volume is a count of price changes, not traded volume. `real_volume` is reported separately and is
  usually 0 for CFDs.
* Session times come from the bridge only. The native package does not expose them.
