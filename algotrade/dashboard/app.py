"""AlgoTrade dashboard (Phase 7). Read-only: shows files the platform writes. No MT5 calls, no orders.

Run:  python -m algotrade.cli dashboard        (binds 127.0.0.1 only)
"""
from __future__ import annotations

import os

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from algotrade.connectors.models import Timeframe
from algotrade.dashboard import data as D
from algotrade.market_data.store import BarStore

LOG = os.environ.get("ALGOTRADE_SHADOW_LOG_DIR", "logs/shadow")
STATE = os.environ.get("ALGOTRADE_SHADOW_STATE_DIR", "data/state_shadow")
DATA = os.environ.get("ALGOTRADE_DATA_DIR", "data/market")
RESEARCH = os.environ.get("ALGOTRADE_RESEARCH_JSON", "reports/research_M15.json")

st.set_page_config(page_title="AlgoTrade", layout="wide")
st.title("AlgoTrade")
st.caption("Read-only view of local platform files. Shadow mode: nothing here sends orders. "
           "Backtest and paper results are not forecasts and not financial advice.")

tab_over, tab_shadow, tab_chart, tab_research, tab_data = st.tabs(
    ["Overview", "Shadow trading", "Chart", "Research", "Data quality"])

# ------------------------------------------------------------------ overview
with tab_over:
    rs = D.runner_status(LOG)
    ro = D.risk_overview(STATE)
    sigs = D.signals(LOG)
    trades = D.paper_trades(LOG)
    c = st.columns(5)
    c[0].metric("Shadow runner", "running" if rs["running"] else "stopped")
    kill = ro["state"]["kill_switch"] or bool(ro["kill_file"])
    c[1].metric("Kill switch", "ON" if kill else "off")
    c[2].metric("Signals logged", len(sigs))
    c[3].metric("Paper trades closed", len(trades))
    c[4].metric("Paper P&L", f"{trades['net'].sum():.2f}" if not trades.empty else "0.00")
    if rs["note"]:
        st.info(rs["note"])
    elif rs["pid"]:
        st.caption(f"shadow runner pid {rs['pid']}")
    if kill:
        st.error(f"Kill switch: {ro['state']['kill_reason'] or ro['kill_file']}")
    left, right = st.columns(2)
    with left:
        st.subheader("Risk limits")
        lim = ro["limits"]
        st.table(pd.DataFrame({"limit": list(lim), "value": [str(v) for v in lim.values()]}))
    with right:
        st.subheader("Shadow risk state")
        stt = {k: v for k, v in ro["state"].items() if k != "sent_order_ids"}
        st.table(pd.DataFrame({"field": list(stt), "value": [str(v) for v in stt.values()]}))
        st.subheader("Open paper positions")
        import json
        from pathlib import Path
        pp = Path(STATE) / "paper_positions.json"
        st.dataframe(pd.DataFrame(json.loads(pp.read_text()).values()) if pp.exists() else pd.DataFrame(),
                     use_container_width=True)

# ------------------------------------------------------------------ shadow
with tab_shadow:
    st.subheader("Signals (newest first)")
    if sigs.empty:
        st.info("No signals yet. Strategies only signal on a newly closed M15 bar that meets their rules.")
    else:
        cols = [c for c in ("time", "bar", "key", "direction", "grade", "status", "lots", "risk_amount", "note",
                            "intent.sl", "intent.tp", "intent.reason") if c in sigs]
        st.dataframe(sigs[cols].iloc[::-1], use_container_width=True)
        if "explanation" in sigs:
            st.subheader("Latest explanations")
            for _, r in sigs.iloc[::-1].head(5).iterrows():
                with st.expander(f"{r.get('bar')}  {r.get('key')}  {r.get('direction')}  grade {r.get('grade')}  "
                                 f"[{r.get('status')}]"):
                    st.text(r.get("explanation") or "")
    st.subheader("Closed paper trades")
    if trades.empty:
        st.info("No closed paper trades yet.")
    else:
        fig = go.Figure()
        for key, g in trades.groupby("key"):
            fig.add_trace(go.Scatter(x=g["exit_time"], y=g["net"].astype(float).cumsum(), mode="lines+markers", name=key))
        fig.update_layout(height=320, margin=dict(l=10, r=10, t=30, b=10), yaxis_title="cumulative paper P&L")
        st.plotly_chart(fig, use_container_width=True)
        summary = trades.groupby("key").agg(trades=("net", "size"), net=("net", "sum"),
                                            win_rate=("net", lambda x: 100 * (x > 0).mean()),
                                            avg_r=("r_multiple", "mean"))
        st.dataframe(summary, use_container_width=True)
        st.dataframe(trades.iloc[::-1], use_container_width=True)
    st.subheader("Risk decisions")
    dec = D.decisions(LOG)
    st.dataframe(dec.iloc[::-1] if not dec.empty else dec, use_container_width=True)

# ------------------------------------------------------------------ chart
with tab_chart:
    store = BarStore(DATA)
    series = store.series()
    if not series:
        st.info(f"No stored bars in {DATA}. Run `python -m algotrade.cli collect`.")
    else:
        syms = sorted({s for s, _ in series})
        a, b, c3 = st.columns(3)
        sym = a.selectbox("Symbol", syms)
        tfs = [tf.value for s_, tf in series if s_ == sym]
        tf = b.selectbox("Timeframe", tfs, index=tfs.index("M15") if "M15" in tfs else 0)
        n = c3.slider("Bars", 100, 3000, 500, step=100)
        bars = store.read(sym, Timeframe(tf)).tail(n)
        fig = go.Figure(go.Candlestick(x=bars["time"], open=bars["open"], high=bars["high"], low=bars["low"],
                                       close=bars["close"], name=sym))
        if not sigs.empty and "intent.symbol" in sigs:
            s_ = sigs[(sigs["intent.symbol"] == sym) & sigs["bar"].notna()].copy()
            s_["bar"] = pd.to_datetime(s_["bar"], utc=True)
            s_ = s_[(s_["bar"] >= bars["time"].min()) & (s_["bar"] <= bars["time"].max())]
            px = bars.set_index("time")["close"].reindex(s_["bar"]).to_numpy()
            fig.add_trace(go.Scatter(x=s_["bar"], y=px, mode="markers", name="shadow signals",
                                     marker=dict(size=11, symbol=["triangle-up" if d == "buy" else "triangle-down"
                                                                  for d in s_["direction"]]),
                                     text=s_["status"]))
        fig.update_layout(height=560, xaxis_rangeslider_visible=False, margin=dict(l=10, r=10, t=30, b=10))
        st.plotly_chart(fig, use_container_width=True)
        st.caption("Bid prices as stored from MT5. Volume is broker tick volume, not exchange volume.")

# ------------------------------------------------------------------ research
with tab_research:
    rep = D.research(RESEARCH)
    if not rep:
        st.info(f"No research report at {RESEARCH}. Run `python -m algotrade.cli research`.")
    else:
        st.subheader("Leaderboard (ranked by hold-out profit factor)")
        st.caption("Hold-out = last 30% of data, evaluated once with parameters chosen on the first 70%. "
                   "'Candidate' also needs a Bonferroni-corrected bootstrap p-value.")
        st.dataframe(D.leaderboard(rep), use_container_width=True)
        st.subheader("Confluence: with vs without the tick-volume filter")
        st.dataframe(D.volume_ab(rep), use_container_width=True)

# ------------------------------------------------------------------ data quality
with tab_data:
    dq = D.data_quality()
    if dq.empty:
        st.info("No reports/data_quality.json. Run `python -m algotrade.cli data-report`.")
    else:
        st.dataframe(dq, use_container_width=True)
