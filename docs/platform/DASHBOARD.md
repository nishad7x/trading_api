# Dashboard (Phase 7)

```bash
pip install -r requirements-dashboard.txt
python -m algotrade.cli dashboard            # http://127.0.0.1:8501 (localhost only)
```

The dashboard is read-only. It shows the files the platform writes and never connects to MT5, so it
cannot place, change or close anything. It can run while the shadow runner holds the bridge port.

| Tab | Shows |
|---|---|
| Overview | Whether the shadow runner is running, the kill switch, signal and paper-trade counts, paper P&L, risk limits, the shadow risk state and open paper positions |
| Shadow trading | Every signal with its risk status, closed paper trades, the cumulative paper P&L per strategy, and risk decisions with the failed checks |
| Chart | Stored candles per symbol and timeframe, with shadow signals marked |
| Research | The walk-forward/hold-out leaderboard and the confluence volume A/B test (`reports/research_M15.json`) |
| Data quality | `reports/data_quality.json`: bars, gaps and spreads per symbol and timeframe |

Paths can be changed with these environment variables:
- `ALGOTRADE_SHADOW_LOG_DIR`
- `ALGOTRADE_SHADOW_STATE_DIR`
- `ALGOTRADE_DATA_DIR`
- `ALGOTRADE_RESEARCH_JSON`
