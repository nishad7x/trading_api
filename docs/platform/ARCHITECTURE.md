# AlgoTrade platform architecture

Built **on top of** awesome-claude-trading without modifying it. The original docs, `code/qtlib.py` and
`code/strategies/*.py` are untouched, and a test runs the original scripts on every change.

## Layout
```text
algotrade/                  new Python package (all platform code)
  config.py                 env/.env settings, SecretStr, loopback + token validation
  cli.py                    gen-token | bridge | check
  connectors/
    models.py               typed AccountInfo, SymbolSpec, Bar, Tick, Position, OrderRequest...
    base.py                 MT5Backend interface; MT5NotConnected / TradingDisabled
    bridge_protocol.py      EA<->Python wire format + command whitelist
    bridge_server.py        FastAPI hub (auth, loopback-only, command queue)
    mt5_bridge.py           MT5Backend over the EA bridge  (macOS + Wine, primary)
    mt5_native.py           MT5Backend over MetaTrader5 pkg (Windows Python, fallback)
    connection_manager.py   bounded-retry connect, health monitor, reconnection
    symbol_mapper.py        broker alias discovery (GOLD, XAUUSD.a, USTEC, EURUSDm, ...)
    server_clock.py         broker server time <-> UTC (DST-aware rules)
    diagnostics.py          section-18 read-only checks 1-10
  market_data/
    store.py                Parquet partitions (symbol/tf/year) + DuckDB `bars` view, idempotent upserts
    collector.py            chunked incremental download, forming bar excluded, short history reported
    quality.py              duplicates, OHLC sanity, gaps classified against broker trading sessions
    clock_detect.py         infer broker DST rule (ny_close / fixed / EU) from weekly opens in H1 history
mql5/MT5BridgeEA.mq5        the bridge EA (independent trading gates)
config/                     strategy classification + generated registry
scripts/                    detect_mt5_macos.sh, build_strategy_registry.py
tests/unit, tests/integration (live tests skipped unless MT5_LIVE=1)
docs/platform/              this folder
```
The spec's suggested top-level folders (`strategies/`, `backtesting/`, `risk/`) already exist in the original
repo as documentation, so new code goes under `algotrade/<module>` to avoid mixing the two.

## Data flow
```text
MT5 terminal (Wine) --MT5BridgeEA--WebRequest--> 127.0.0.1:8799 bridge_server (token, loopback)
                                                      |
                                        BridgeBackend (MT5Backend)
                                                      |
   market_data -> indicators/structure/regime -> strategies -> scoring -> RISK (deterministic) -> execution
                                                      |                                   |
                                           LLM agents (read/explain only)        order_send gate (Python) + EA gate
```
LLM agents never hold a handle to `order_send`. Sizing, approval and the send call are deterministic code.

## Phase plan and status
| Phase | Scope | Status |
|---|---|---|
| 1 | Repo analysis, integration decision, strategy registry | **done** (this change) |
| 2 | MT5 connectivity + account verification | **done; live read-only check 10/10 PASS on Alpari demo (2026-12-11)** |
| 3 | Data collection: Parquet + DuckDB, incremental, gap detection, broker-clock detection, 3y default | **code + tests done; first live collection pending** |
| 4 | Indicators, SMC primitives (deterministic), strategy engine, intraday bid/ask event backtester extending qtlib's rules | **first part in progress** (see BACKTESTING.md) |
| 5 | Risk engine (broker-spec lot sizing, limits, circuit breakers) + execution validation | |
| 6 | Agents (LangGraph) + explainability records | |
| 7 | Dashboard (Streamlit) | |
| 8 | Shadow trading | |
| 9 | Authorised demo execution test (one order, explicit approval) | |
| 10 | Performance analysis, hardening | |

## Non-negotiables carried from the original repo's CLAUDE.md
Next-bar execution, costs on every trade, net and gross plus hold-out reporting, disclosed variants, and no
live orders without guardrails. Extended here with: demo-only by default, real trading disabled unless every
guard is set by hand, no fabricated connection or market data.
