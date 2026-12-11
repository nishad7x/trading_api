# Strategies and backtesting (Phase 4, first part)

```bash
python -m algotrade.cli backtest                         # all strategies, XAUUSD + NAS100, M15
python -m algotrade.cli backtest --tf H1 --strategy ema_crossover donchian_breakout
python -m algotrade.cli backtest --spread-mult 2 --slippage 5 --commission 3.5   # stress test
```
The command prints in-sample and hold-out results side by side and writes `reports/backtest.json`.
The hold-out is the **last 30%** of the data. It is never used for tuning.

## Execution assumptions (`algotrade/backtesting/engine.py`)
| Topic | Rule |
|---|---|
| Prices | MT5 bars are bid prices. Ask = bid + that bar's recorded spread (× `--spread-mult`) |
| Fill timing | A signal at bar *t* close fills at bar *t+1* open, never on the same candle |
| Stop and target in the same bar | **Stop assumed first**, which is conservative. Tick-level resolution comes in a later step |
| Gaps | A stop jumped by a gap fills at the open, which is worse than the stop |
| Sizing | Risk % of equity ÷ (stop distance in ticks × broker tick value), rounded **down** to the lot step |
| Rejections | Trades with no stop, a stop inside the broker stop level, or a minimum lot that exceeds the risk are logged in `rejections` and **not** taken |
| Costs | Spread, commission per lot per side, slippage, and broker swap (triple day from the broker) |

## Strategies so far (`algotrade/strategies/library.py`)
`ema_crossover`, `adx_trend`, `supertrend`, `donchian_breakout`, `rsi_reversal`,
`bollinger_reversion`, `zscore_reversion`, `smc_structure_break`. The default parameters are round
starting values, not tuned. Every strategy is tested for look-ahead: appending future bars must never
change past signals.

## Smart Money Concepts definitions
See the docstring of `algotrade/market_structure/smc.py`. Swings are only reported once they are
confirmed, so BOS and CHoCH use only confirmed swings, and sweeps use the swing levels known on the
previous bar.

## Not yet done (next PRs)
Walk-forward optimisation, Monte Carlo and bootstrap tests, regime and session breakdowns, the remaining
strategy families (sessions, VWAP, volume, volatility), the A* confluence framework and its volume-filter
A/B test, and tick-based resolution of same-bar stop/target hits.
