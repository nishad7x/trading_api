# Shadow trading (Phase 8)

Shadow trading runs the watchlist strategies on live Alpari bars, passes every signal through the
real risk engine against the live account, and follows each approved signal as a **paper** position.
**It never sends an order.** The execution gate is built with mode forced to `shadow`, whatever
`ALGOTRADE_MODE` says, and a test checks this.

```bash
python -m algotrade.cli shadow --once          # one pass, prints events
scripts/run_shadow.sh                          # background loop on macOS (caffeinate keeps the Mac awake)
python -m algotrade.cli shadow-report          # signals and paper results per strategy
kill "$(cat logs/shadow/runner.pid)"           # stop
```

- **Watchlist:** `config/watchlist.yaml`. The parameters are the walk-forward final parameters from
  the research run.
- **When it acts:** once per newly completed M15 bar. The forming bar is never used.
- **Paper fills** use the backtester's rules:
  - entry at the next bar's open, with buys at the ask (open + that bar's spread)
  - the stop is assumed first when the stop and target fall in the same bar
  - P&L uses the broker's OrderCalcProfit figure from the risk decision
- **Files:**
  - `logs/shadow/signals.jsonl`: every signal, with the risk status and the reasons
  - `logs/shadow/decisions.jsonl`: every risk check
  - `logs/shadow/trades.jsonl`: closed paper trades
  - `data/state_shadow/`: paper positions and shadow risk state, separate from the demo and real state
- **What to compare:** after 4–8 weeks, compare each strategy's paper profit factor, win rate and
  average R with its hold-out backtest. If the live signals diverge, that points to a
  data/timing/cost difference or a curve-fit result. Either way, it isn't ready for Phase 9.
- **Keep it running:** the Mac must stay on, and MT5 must stay open with MT5BridgeEA attached to one
  chart. Only one bridge process can listen on port 8799, so stop the shadow runner before you run
  `collect`, `check` or `risk-dryrun`.
