"""Compact local panel for watching the bot next to Kalshi.

  python -m kalshi_btc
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
from kalshi_btc.live import latest_live
from kalshi_btc.runner import running as collector_running
from kalshi_btc.runner import start as start_collector
from kalshi_btc.runner import stop as stop_collector
from kalshi_btc.score import accuracy, brier, window_rows
from kalshi_btc.settings import apply_exit_settings, load_exit_settings, save_exit_settings

ROOT = Path(__file__).resolve().parent


def money(value):
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def pct(value):
    return "off" if value is None else f"{value:g}%"


def signal_label(signal):
    return {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(signal, "DO NOT BUY")


def hide_held_predictions(snapshots, open_trades):
    show = snapshots.copy()
    if open_trades.empty or show.empty:
        return show
    mask = pd.Series(False, index=show.index)
    for trade in open_trades.itertuples(index=False):
        mask = mask | ((show["ticker"] == trade.ticker) & (show["ts"] > trade.ts))
    return show[~mask]


st.set_page_config(
    page_title="KXBTC 15-minute",
    layout="centered",
    initial_sidebar_state="collapsed",
)
st.markdown(
    """
    <style>
      .block-container { max-width: 440px; padding-top: 1.1rem; padding-bottom: 2rem; }
      div[data-testid="stMetricValue"] { font-size: 1.35rem; }
      .signal { font-size: 1.85rem; font-weight: 700; margin: 0.35rem 0 0.2rem 0; }
      .muted { color: #9aa3ad; font-size: 0.92rem; }
      header, .stAppHeader, [data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"] { display: none !important; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("KXBTC 15-minute")
st.caption("Paper only. This panel places no Kalshi orders.")

conn = connect(ROOT / "btc15m.db")
saved_stop, saved_take = load_exit_settings(conn)
conn.close()

if "stop_on" not in st.session_state:
    st.session_state.stop_on = saved_stop is not None
    st.session_state.take_on = saved_take is not None
    st.session_state.stop_pct = 20.0 if saved_stop is None else float(saved_stop)
    st.session_state.take_pct = 20.0 if saved_take is None else float(saved_take)

left, right = st.columns(2)
with left:
    st.checkbox("Stop loss", key="stop_on")
    st.number_input(
        "Stop loss % of buy-in",
        min_value=1.0,
        step=1.0,
        key="stop_pct",
        disabled=not st.session_state.stop_on,
    )
with right:
    st.checkbox("Take profit", key="take_on")
    st.number_input(
        "Take profit % of buy-in",
        min_value=1.0,
        step=1.0,
        key="take_pct",
        disabled=not st.session_state.take_on,
    )
st.caption("Example: buy at 0.50 with 20 sells near 0.40 for a stop, or 0.60 for take profit.")

start_col, stop_col = st.columns(2)
if start_col.button("Start", use_container_width=True, type="primary"):
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
    )
    conn.close()
    start_collector()
if stop_col.button("Stop", use_container_width=True):
    stop_collector()

if st.button("Apply exits", use_container_width=True):
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
    )
    conn.close()


@st.fragment(run_every=5)
def live_panel():
    conn = connect(ROOT / "btc15m.db")
    apply_exit_settings(conn)
    view = latest_live(conn)
    windows = window_rows(conn)
    snapshots = pd.read_sql_query(
        "SELECT * FROM snapshots ORDER BY ts DESC LIMIT 200", conn
    )
    trades = pd.read_sql_query("SELECT * FROM paper_trades ORDER BY ts DESC", conn)
    open_trades = pd.read_sql_query(
        "SELECT ticker, ts FROM paper_trades WHERE pnl IS NULL", conn
    )
    results = pd.read_sql_query(
        "SELECT ticker, result, expiration_value FROM results ORDER BY ticker DESC",
        conn,
    )
    conn.close()

    pnl_col, trade_col = st.columns(2)
    pnl_col.metric("Paper P&L", f"${view['paper_pnl']:.2f}")
    trade_col.metric("Closed trades", int(view["closed_trades"]))

    running = collector_running() or view["status"] == "running"
    status = "Scanning" if running else "Idle"
    if view["status"] == "error" and view["detail"]:
        status = f"Error: {view['detail']}"
    st.markdown(f"<div class='muted'>{status}</div>", unsafe_allow_html=True)

    live_tab, trades_tab, score_tab, history_tab = st.tabs(
        ["Live", "Trades", "Score", "History"]
    )

    with live_tab:
        snapshot = view["snapshot"]
        if snapshot is None:
            st.write("Press Start to scan the open Kalshi window.")
        else:
            mins = snapshot["mins_left"]
            st.write(f"**{snapshot['ticker']}**")
            holding = view["holding"]
            if mins is not None and mins <= 0 and holding is None:
                st.write("Window closed. Waiting for the next market.")
            elif holding is None:
                st.write(f"{mins:.1f} min left")
                st.write(
                    f"BTC {snapshot['spot']:,.2f} vs {snapshot['strike']:,.2f}"
                )
                chart = snapshot.get("chart_side") or "n/a"
                p_up = snapshot["p_up"]
                p_text = "n/a" if p_up is None else f"{p_up:.0%}"
                st.write(
                    f"Model Up {p_text}   Chart {chart}"
                )
                st.write(
                    f"Up ask {money(snapshot['yes_ask'])}   "
                    f"Down ask {money(snapshot['no_ask'])}"
                )
                st.markdown(
                    f"<div class='signal'>{signal_label(snapshot['signal'])}</div>",
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f"<div class='signal'>HOLDING {holding['side']}</div>",
                    unsafe_allow_html=True,
                )
                st.write(f"Bought 1 @ {holding['price']:.2f}")
                st.write(f"Bid {money(holding['bid'])}")
                st.write(
                    f"Stop {money(holding['stop_price'])}   "
                    f"Take {money(holding['take_price'])}"
                )
                st.write("Waiting for stop, take profit, or window close.")
            if view["age_seconds"] is not None:
                st.caption(f"Updated {view['age_seconds']:.0f}s ago")

        last = view["last_closed"]
        if last is not None:
            reason = last["exit_reason"] or "SETTLEMENT"
            st.write(
                f"Last exit: {last['side']} {reason}  "
                f"P&L ${last['pnl']:.2f}"
            )
        st.caption(
            f"Exits: stop {pct(view['stop_pct'])}, take profit {pct(view['take_pct'])}."
        )

    with trades_tab:
        if trades.empty:
            st.write("No paper trades yet.")
        else:
            paper = trades.copy()
            paper["time"] = pd.to_datetime(paper["ts"], unit="s", utc=True).dt.strftime("%H:%M:%S")
            paper["exit"] = paper.apply(
                lambda row: "open"
                if pd.isna(row["pnl"])
                else (row["exit_reason"] or "SETTLEMENT"),
                axis=1,
            )
            paper["pnl"] = paper["pnl"].map(lambda value: "" if pd.isna(value) else f"{value:.2f}")
            st.dataframe(
                paper[["time", "side", "price", "exit", "pnl"]],
                use_container_width=True,
                hide_index=True,
            )

    with score_tab:
        if not windows:
            st.write("Scores appear after windows settle.")
        else:
            model = []
            market = []
            for row in windows:
                outcome = 1.0 if row["result"] == "yes" else 0.0
                midpoint = (row["yes_bid"] + row["yes_ask"]) / 2
                model.append((row["p_up"], outcome))
                market.append((midpoint, outcome))
            st.metric("Settled windows", len(windows))
            st.write(f"Model Brier {brier(model):.4f}")
            st.write(f"Market Brier {brier(market):.4f}")
            st.write(
                f"Direction: model {accuracy(model):.1%}, "
                f"market {accuracy(market):.1%}"
            )
            if view["closed_trades"]:
                st.write(
                    f"Profitable exits: {view['wins'] / view['closed_trades']:.1%}"
                )
            st.caption("Lower Brier is better. Judge this by settled windows.")

    with history_tab:
        show = hide_held_predictions(snapshots, open_trades)
        if show.empty:
            st.write("No snapshots yet.")
        else:
            show = show.copy()
            show["time"] = pd.to_datetime(show["ts"], unit="s", utc=True).dt.strftime("%H:%M:%S")
            show["mins_left"] = show["mins_left"].round(1)
            show["p_up"] = show["p_up"].round(3)
            show["buy"] = show["signal"].map(
                {"UP": "BUY UP", "DOWN": "BUY DOWN", "SKIP": "DO NOT BUY"}
            )
            st.dataframe(
                show[["time", "mins_left", "p_up", "buy"]],
                use_container_width=True,
                hide_index=True,
            )
        if not results.empty:
            st.dataframe(results, use_container_width=True, hide_index=True)


live_panel()
