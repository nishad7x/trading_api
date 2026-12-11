# Strategies, backtesting and validation (Phase 4)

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

## Research run: walk-forward, hold-out, stress, Monte Carlo (`algotrade/backtesting/validation.py`)
```bash
python -m algotrade.cli research                       # all strategies, XAUUSD + NAS100, M15
python -m algotrade.cli research --strategy confluence donchian_breakout --commission 3.5
```
For every strategy and symbol:
1. **Split once.** The first 70% is the research period and the last 30% is the hold-out.
2. **Walk-forward** on the research period only. It is cut into 6 blocks. Each step picks the best
   parameter set from a small, pre-declared grid (`PARAM_GRIDS`) on 2 blocks and tests it on the next
   one, for 4 out-of-sample steps. The output reports out-of-sample PF, efficiency (out-of-sample vs
   in-sample objective) and parameter stability (how often the same set was picked).
3. **Hold-out, evaluated once,** with the parameters that scored best on the whole research period.
   It is never used to choose parameters.
4. **Stress test:** the hold-out again with double spread and +5 points slippage.
5. **Monte Carlo:** bootstraps the out-of-sample trades 2,000 times and reports the spread of final
   return and drawdown, and the chance of a drawdown worse than 10%. It shows sequence risk only. It
   cannot create edge.
6. **Breakdowns** of out-of-sample trades by session, trend regime, volatility regime, direction and
   weekday, using the regime known at the signal bar.
7. **Leaderboard,** ranked by hold-out PF. "Candidate for shadow trading" needs all of these:
   - at least 100 hold-out trades
   - hold-out PF of 1.2 or more
   - walk-forward PF of 1.1 or more
   - stressed PF of 1.05 or more
   - a bootstrap p-value below 0.05 ÷ (number of strategy × symbol rows tested), a Bonferroni
     correction, because many variants are tried at once

   Anything else is "weak / inconclusive", "no edge" or "insufficient trades".

## Regimes and sessions (`algotrade/regime`)
- **Trend:** `trend_up` / `trend_down` need ADX ≥ 25 with EMA50 and the close on the same side of
  EMA200. `range` means ADX < 20. Anything else is `transition`.
- **Volatility:** ATR percentile within its trailing 2,000 bars (low, normal or high).
- **Sessions:** fixed UTC hours: Asia 00–07, London 07–13, overlap 13–16, New York 16–21, late 21–24.
  They are not DST-adjusted.
- **Filters:** any strategy accepts `sessions=(...)` and `regimes=(...)` to keep only signals in those labels.

## A* confluence (`algotrade/strategies/confluence.py`)
- **Direction:** the EMA50/EMA200 trend.
- **Trigger:** a momentum close beyond the previous bar after a pullback to EMA50 or into
  discount/premium.
- **Grading:** 1 point each for structure (last BOS/CHoCH), location, liquidity sweep, momentum
  (RSI side and MACD histogram), ADX strength, and relative tick volume. The grade is A* with no
  points missing, A with 1 missing, B with 2, and C otherwise.
- **Vetoes:** RSI against the direction, or relative tick volume below 0.7 (volume veto only when
  volume is used).
- **A/B test:** the `research` command runs it with and without the volume factor and veto, at
  minimum grades A*, A and B. It reports both periods and a bootstrap 95% interval for the difference
  in mean trade.
- **Tick volume** is broker price-change activity, not exchange volume.

## New strategy families
- `session_breakout`: the first close outside the Asia range during London, at most once per side per day.
- `vwap_reversion`: price comes back within k ATR of the daily tick-volume-weighted VWAP.
- `volatility_squeeze`: a Donchian break within 5 bars of a Bollinger-width squeeze.

## Not yet done
- Tick-based resolution of same-bar stop/target hits.
- The ML module.
- Portfolio-level backtests across both symbols.
- Commission is not known for the Alpari account. Pass `--commission` once it is.
