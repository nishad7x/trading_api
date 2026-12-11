# AlgoTrade: MT5 platform on awesome-claude-trading

Research and execution platform for XAUUSD and NAS100 (USTEC/US100) on MetaTrader 5 (EURUSD optional via `ALGOTRADE_SYMBOLS`), built on
macOS + Wine. **Educational and research software, not financial advice. No profitability is claimed or
implied.**

| Doc | What it covers |
|---|---|
| [INTEGRATION_DECISION.md](INTEGRATION_DECISION.md) | Why an EA bridge, the security model, limitations |
| [MACOS_WINE_SETUP.md](MACOS_WINE_SETUP.md) | Install, first live read-only check, troubleshooting |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Layout, data flow, phase plan and status |
| [../../config/strategy_registry.yaml](../../config/strategy_registry.yaml) | All 44 repo strategies with applicability to our instruments |

Quick start (on the Mac):
```bash
pip install -r requirements.txt && cp .env.example .env
python -m algotrade.cli gen-token   # put in .env and the EA input
bash scripts/detect_mt5_macos.sh    # find MT5 / MQL5 folder
python -m algotrade.cli check       # read-only live test
pytest                              # unit tests (no terminal needed)
```
