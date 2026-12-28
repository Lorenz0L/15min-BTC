"""Local dashboard. Run from the repository root:

  streamlit run dashboard.py
"""

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kalshi_btc.db import connect
from kalshi_btc.score import window_rows

st.set_page_config(page_title="KXBTC15M research", layout="wide")
st.title("Kalshi BTC 15-minute research")
st.caption(
    "Local only. Paper results are simulated. This is not a live trading record "
    "and not financial advice."
)

conn = connect()
snapshot_count = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
snapshots = pd.read_sql_query(
    "SELECT * FROM snapshots ORDER BY ts DESC LIMIT 500", conn
)
results = pd.read_sql_query("SELECT * FROM results", conn)
trades = pd.read_sql_query("SELECT * FROM paper_trades ORDER BY ts DESC", conn)
windows = window_rows(conn)
conn.close()

settled_windows = len(windows)
paper_settled = (
    trades[trades["result"].isin(["yes", "no"])] if not trades.empty else trades
)

col1, col2, col3, col4 = st.columns(4)
col1.metric("Snapshots", snapshot_count)
col2.metric("Settled windows scored", settled_windows)
col3.metric("Paper trades", 0 if trades.empty else len(trades))

if paper_settled is not None and not paper_settled.empty:
    wins = (
        ((paper_settled["side"] == "UP") & (paper_settled["result"] == "yes"))
        | ((paper_settled["side"] == "DOWN") & (paper_settled["result"] == "no"))
    ).mean()
    col4.metric("Paper net P&L", f"${paper_settled['pnl'].sum():.2f}")
    st.write(
        f"Paper win rate: {wins:.1%} across {len(paper_settled)} settled paper trades."
    )
else:
    col4.metric("Paper net P&L", "$0.00")
    st.write("No settled paper trades yet. Win rate and P&L will show up here.")

st.subheader("Model vs market")
if not windows:
    st.info("Leave the collector running until some windows settle, then refresh.")
else:
    model_brier = 0.0
    market_brier = 0.0
    model_hits = 0
    market_hits = 0
    for row in windows:
        outcome = 1.0 if row["result"] == "yes" else 0.0
        midpoint = (row["yes_bid"] + row["yes_ask"]) / 2
        model_brier += (row["p_up"] - outcome) ** 2
        market_brier += (midpoint - outcome) ** 2
        model_hits += int((row["p_up"] >= 0.5) == bool(outcome))
        market_hits += int((midpoint >= 0.5) == bool(outcome))
    n = len(windows)
    left, right = st.columns(2)
    left.metric("Model Brier", f"{model_brier / n:.4f}")
    right.metric("Market Brier", f"{market_brier / n:.4f}")
    st.write(
        f"Direction accuracy on {n} windows: "
        f"model {model_hits / n:.1%}, market midpoint {market_hits / n:.1%}."
    )
    st.caption("Lower Brier is better. Beating the market price is the test that matters.")

st.subheader("Latest snapshots")
if snapshots.empty:
    st.write("No snapshots yet. Run `python -m kalshi_btc` first.")
else:
    show = snapshots.copy()
    show["time"] = pd.to_datetime(show["ts"], unit="s", utc=True)
    show["mins_left"] = show["mins_left"].round(1)
    show["p_up"] = show["p_up"].round(3)
    st.dataframe(
        show[
            [
                "time",
                "ticker",
                "mins_left",
                "spot",
                "strike",
                "p_up",
                "yes_ask",
                "no_ask",
                "signal",
            ]
        ],
        use_container_width=True,
        hide_index=True,
    )

st.subheader("Paper trades")
if trades.empty:
    st.write("No paper trades yet. A trade is recorded only when the model sees enough edge.")
else:
    paper = trades.copy()
    paper["time"] = pd.to_datetime(paper["ts"], unit="s", utc=True)
    st.dataframe(
        paper[
            ["time", "ticker", "mode", "side", "price", "fee", "p_side", "result", "pnl"]
        ],
        use_container_width=True,
        hide_index=True,
    )

if not results.empty:
    st.subheader("Window results")
    st.dataframe(results, use_container_width=True, hide_index=True)
