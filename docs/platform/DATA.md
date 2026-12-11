# Market data (Phase 3)

All data comes from the connected MT5 broker through the bridge. Nothing is downloaded from
third parties, and nothing is interpolated or filled in.

## Commands (on the Mac, with MT5BridgeEA attached)
```bash
python -m algotrade.cli collect                     # all timeframes M1..D1, 3 years (HISTORY_YEARS)
python -m algotrade.cli collect --tf M15 H1 --years 1
python -m algotrade.cli data-report                 # quality + broker clock detection -> reports/data_quality.json
python -m algotrade.cli renormalize                 # after changing BROKER_CLOCK: re-time stored bars from raw server time
```
Re-running `collect` is incremental. It resumes from the last stored bar and never duplicates.

## Before the first 3-year M1/M5 download
MT5 returns at most **Max bars in chart** bars per symbol and timeframe (default 100,000, which is about
70 days of M1). Set **Tools → Options → Charts → Max bars in chart → Unlimited**, then restart MT5. If
history still starts later than requested, the broker doesn't serve older data. The collector prints a
note when this happens and never pads the data.

## Storage
`data/market/bars/symbol=<SYM>/tf=<TF>/year=<YYYY>.parquet` (git-ignored). Query it with DuckDB:
```python
from algotrade.market_data.store import BarStore
con = BarStore("data/market").duckdb()
con.sql("select symbol, tf, count(*), min(time), max(time) from bars group by 1,2").show()
```

| Column | Meaning |
|---|---|
| `time` | Bar open time, **UTC**, converted with `BROKER_CLOCK` |
| `server_epoch` | Raw broker server time, kept so a wrong clock rule can be corrected later |
| `tick_volume` | Number of price changes in the bar. **This is not traded volume** |
| `real_volume` | Exchange-traded volume. Usually 0 for CFDs, and the report says whether it is present |
| `spread` | Spread in points as recorded by the broker for the bar. This is the historical spread used for cost modelling |

Only completed bars are stored. The forming bar is always read live (`collector.latest_bars`).

## Broker clock
`data-report` looks at when each trading week opens in H1 history and suggests a `BROKER_CLOCK`
setting (`ny_close`, `fixed:+120` or `tz:Europe/Athens`). Set it in `.env` and re-run `collect`, so the
UTC times are right across daylight-saving changes. The raw `server_epoch` column never changes.

## Gap report
Each missing bar is checked against the broker's trading sessions:
* `closed`: outside every session (weekend or daily break). This is normal.
* `in-session-missing`: inside a session. This is either a broker holiday, which the session table
  doesn't list, or genuinely missing data. The JSON report lists these runs by date so you can tell which.
