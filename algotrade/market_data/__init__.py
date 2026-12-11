"""Historical and live market data from the connected MT5 broker, stored as Parquet + DuckDB.

Nothing in this package fills, interpolates or synthesises missing data. Gaps are detected
and reported; whether a gap is a market closure or missing data is decided from the
broker's own trading sessions.
"""
