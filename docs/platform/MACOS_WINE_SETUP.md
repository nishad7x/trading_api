# macOS + Wine setup, and the first live read-only test

Everything below runs on **your Mac**. It is read only: no orders are placed.

## 0. Prerequisites
* MetaTrader 5 for Mac (official app from metatrader5.com or your broker), logged into your **demo** account.
* Python 3.9+ on macOS. The built-in `python3` (3.9) works; 3.12 from Homebrew (`brew install python@3.12`) is recommended because 3.9 no longer gets security fixes.

## 1. Find your installation
```bash
bash scripts/detect_mt5_macos.sh
```
This prints the Wine prefix, `terminal64.exe`, the `MQL5/Experts` folder and whether MT5 is running. The
official app's default prefix is
`~/Library/Application Support/net.metaquotes.wine.metatrader5/drive_c/Program Files/MetaTrader 5`.

## 2. Python side
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m algotrade.cli gen-token          # copy the output
# edit .env: BRIDGE_TOKEN=<that value>
```

## 3. Install the EA
1. In MT5: **File → Open Data Folder**, then open `MQL5/Experts`. Copy `mql5/MT5BridgeEA.mq5` there. (Finder
   alternative: the `MQL5/Experts` path printed in step 1.)
2. Open MetaEditor (F4), open `MT5BridgeEA.mq5`, press **Compile** (F7). Expect `0 errors`. If there are
   errors, send the compiler output. Do not edit around them.
3. **Tools → Options → Expert Advisors**:
   * tick **Allow algorithmic trading** (needed for the EA to run at all; trading itself stays off in the EA);
   * tick **Allow WebRequest for listed URL** and add `http://127.0.0.1:8799`.
4. Open any chart (for example XAUUSD M15) and drag **MT5BridgeEA** onto it. In the inputs:
   * `BridgeToken` = the same token as in `.env`
   * leave `AllowTrading=false` and `AllowRealAccount=false`
5. The Experts tab should show `MT5BridgeEA 0.1.0 started. trading=disabled real=disabled ...`.

## 4. Run the read-only check
```bash
python -m algotrade.cli check
```
It starts the bridge, waits for the EA, and runs the 10 read-only steps: terminal, connection, account,
demo/real, symbol discovery (XAUUSD/NAS100 aliases; set `ALGOTRADE_SYMBOLS` to change), M15 candles, bid/ask, positions, symbol specs, and
`order_check` (broker validation only, **never sent**). The report is saved to
`reports/mt5_readonly_check.json`. Review it before sharing, because it includes your account number and
balances (the account holder name is left out).

Equivalent pytest form: `MT5_LIVE=1 pytest tests/integration -s`.

## Optional: native backend (Windows Python inside Wine)
Install Windows Python into the same prefix
(`WINEPREFIX=<prefix> wine python-3.12.x-amd64.exe`), then
`wine python -m pip install MetaTrader5 -r requirements.txt` and run the CLI with that interpreter and
`MT5_BACKEND=native`. This path is less reliable under Wine. Use it only if the bridge cannot work for you.

## Troubleshooting
| Symptom | Fix |
|---|---|
| CLI says `No EA heartbeat` | EA not attached, or the smiley/hat icon on the chart is grey: enable **Algo Trading** in the toolbar |
| Experts log: `WebRequest blocked` / error 4014 | Add `http://127.0.0.1:8799` exactly (scheme and port) to the allow-list, then re-attach the EA |
| Experts log: `HTTP 401` | Token in the EA input differs from `BRIDGE_TOKEN` |
| Experts log: `HTTP 426` | EA and Python versions differ: copy the current `.mq5` and recompile |
| `bridge unreachable (err 5203/5200)` | Python bridge not running, or another program owns port 8799 (change `BRIDGE_PORT` and the allow-list URL) |
| Step 2 says broker link DOWN | Terminal is not logged in, or the broker server is unreachable |
| Step 7 WARN stale ticks | Market closed (weekend or daily break). Re-run during market hours |
| Step 9 WARN zero tick value | Symbol not synced yet: open it in Market Watch once, then re-run |
| Times off by one hour in old data | Set `BROKER_CLOCK` (often `ny_close`) |
