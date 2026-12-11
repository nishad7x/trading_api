# AGENTS.md: rules for coding agents (Codex, Claude Code) in this repo

Read `CLAUDE.md` (original teaching repo rules) and `docs/platform/ARCHITECTURE.md` first.

1. Do not modify the original repository content (`strategies/`, `code/`, docs, translations) unless asked. New code goes in `algotrade/`, `mql5/`, `config/`, `scripts/`, `tests/`, `docs/platform/`.
2. Never fabricate MT5 connection results, account data, market data, backtest results or metrics. If the terminal is unavailable, raise `MT5NotConnected` and say so.
3. Never write credentials to files, logs, tests or prompts. Use `.env` (git-ignored) and `SecretStr`. Never send credentials or `.env` content to an LLM.
4. LLM-driven code must never call `order_send`. Position sizing, risk approval and order submission are deterministic code paths.
5. Default execution mode is `shadow`. Demo orders need `ALGOTRADE_MODE=demo`, a broker-reported DEMO account and EA `AllowTrading=true`. Real trading is never switched on automatically.
6. Backtests: signals use data available at decision time only, execution on the next bar or tick, bid/ask and broker costs always charged. Report gross and net, in-sample and hold-out.
7. Run `pytest` before committing. Live tests: `MT5_LIVE=1 pytest tests/integration` (read only).
8. No martingale, unbounded grid or loss-doubling logic.
