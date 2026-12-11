# Risk engine and execution gate (Phase 5)

Every order, whoever proposes it (a strategy, an agent or a person), takes one path:

```
TradeIntent -> RiskEngine.evaluate -> audit log -> mode gate -> order_check -> order_send
```

- **TradeIntent** (`algotrade/risk/engine.py`) holds the symbol, direction, stop, target, strategy
  and reason. It has **no size field**: the risk engine decides the size.
- **RiskEngine** is deterministic Python with no LLM in the path. It reports every check, passed or
  failed.
- **ExecutionGate** (`algotrade/execution/gate.py`) is the only code that calls `order_send`. It
  only opens market positions with a stop-loss. It has no modify or close path, so manual trades and
  other EAs' positions cannot be touched.

## Checks (all must pass)
| Check | Rule (defaults from `config/risk.yaml`) |
|---|---|
| kill_switch | Off. It is turned on by `cli kill`, by a `data/state/KILL_SWITCH` file, or automatically by a max-drawdown breach. Only `cli kill --reset` clears it |
| account_trading | The broker allows trading and EA trading on the account |
| symbol_allowed / symbol_trade_mode | The symbol is in `ALGOTRADE_SYMBOLS`, and the broker allows that direction |
| stop_loss | Mandatory, on the correct side, and at least the broker stop + freeze level |
| take_profit | On the correct side, with reward:risk ≥ 1.0 |
| spread | ≤ 40 points for XAUUSD and NAS100 (typical spreads are about 12 and 10) |
| session / news_blackout | Optional session whitelist, plus UTC blackout windows (e.g. FOMC, NFP) |
| daily_loss / weekly_loss | Equity vs. the start of the UTC day and ISO week: −2% / −5% |
| max_drawdown | −10% from peak equity. Also trips the kill switch, which then needs a manual reset |
| max_positions | 2 open, and 1 per symbol. Only positions in the platform's magic range 70000000–79999999 count |
| trades_per_day / loss_streak | At most 10 entries a day, with a pause for the rest of the day after 3 losses in a row |
| tick_value | If the EA answers `calc_profit`, MT5's own `OrderCalcProfit` gives the loss per lot at the stop, and that figure is used for sizing. If not, the symbol's tick value must equal contract size × tick size when the profit currency is the account currency, otherwise the trade is blocked. Alpari demo reports an XAUUSD tick value of 0.1 against a 100 oz contract, which would size trades 10× too big |
| position_size | Lots = equity × 0.5% ÷ (stop distance ÷ tick size × tick value), rounded **down** to the lot step. Rejected if the minimum lot would risk more than 1% |

`config/risk.yaml` can tighten these limits. It cannot go above the hard caps in
`algotrade/risk/limits.py`, and unknown keys are rejected, so a typo cannot silently loosen risk.
The state in `data/state/risk_state.json` (day/week start equity, peak, trade counts, kill switch)
is written atomically and survives restarts.

## Modes (`ALGOTRADE_MODE`; nothing switches it automatically)
| Mode | Behaviour |
|---|---|
| shadow (default) | Logs the decision and the order it would send. Never calls the broker's order functions |
| demo | Sends only if the broker reports a **demo** account. It runs `order_check` first, enables bridge trading for that one call, then disables it again. The same signal is never sent twice |
| real | Refused unless `REAL_TRADING_ENABLED=true`, the broker reports a real account, its login equals `REAL_TRADING_CONFIRM_LOGIN`, **and** a person approves that specific order. There is no default approver |

The EA keeps its own independent gates (`AllowTrading=false` and `AllowRealAccount=false` by
default, plus the magic range), so a bug on the Python side alone cannot place a trade.

Every decision is appended to `logs/decisions.jsonl` with all of its checks.

## Commands
```bash
python -m algotrade.cli risk-status                  # limits + persisted state
python -m algotrade.cli kill --reason "NFP"          # stop new entries now
python -m algotrade.cli kill --reset                 # operator clears it
python -m algotrade.cli risk-dryrun --symbol XAUUSD --direction buy --sl-points 500   # live account, never sends
```
