"""Compact local panel for watching the bot next to Kalshi.

  python -m kalshi_btc
      Starts the panel, scanner, paper trading, and training.
"""

import html
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kalshi_btc.config import POLL_SECONDS
from kalshi_btc.db import connect
from kalshi_btc.live import latest_live
from kalshi_btc.runner import running as collector_running
from kalshi_btc.runner import start as start_collector
from kalshi_btc.runner import stop as stop_collector
from kalshi_btc.score import accuracy, brier, window_rows
from kalshi_btc.settings import apply_exit_settings, load_exit_settings, save_exit_settings
from kalshi_btc.train import load_model

ROOT = Path(__file__).resolve().parent


def money(value):
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def chance(value):
    return "n/a" if value is None else f"{value:.0%}"


def signed(value):
    if value is None:
        return "n/a"
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return f"{sign}${abs(value):.2f}"


def esc(value):
    return html.escape("" if value is None else str(value))


def hide_held_predictions(snapshots, open_trades, closed_tickers):
    show = snapshots.copy()
    if show.empty:
        return show
    mask = pd.Series(False, index=show.index)
    locked = set()
    if not open_trades.empty:
        for trade in open_trades.itertuples(index=False):
            locked.add(trade.ticker)
            buy_rows = show[(show["ticker"] == trade.ticker) & (show["signal"].isin(["UP", "DOWN"]))]
            buy_ts = trade.ts if buy_rows.empty else min(float(trade.ts), float(buy_rows["ts"].min()))
            mask = mask | ((show["ticker"] == trade.ticker) & (show["ts"] > buy_ts))
    for ticker, group in show.groupby("ticker"):
        if ticker in locked:
            continue
        buys = group[group["signal"].isin(["UP", "DOWN"])]
        if buys.empty:
            continue
        buy_ts = float(buys["ts"].min())
        mask = mask | ((show["ticker"] == ticker) & (show["ts"] > buy_ts))
    return show[~mask]


def scan_phase(view, running):
    status = view.get("status") or "stopped"
    if status == "error" and running:
        return "error"
    if not running or status == "stopped":
        return "stopped"
    if status == "scanning":
        return "scanning"
    seconds = view.get("seconds_to_scan")
    if status in {"waiting", "running"} and seconds is not None and seconds <= 0.4:
        return "scanning"
    return "waiting"


def render_scan_strip(view, running):
    phase = scan_phase(view, running)
    holding = view.get("holding") is not None or view.get("locked")
    next_label = "Next check" if holding else "Next prediction"
    next_ts = view.get("next_scan_ts") or 0
    detail = esc(view.get("detail") or "")
    if phase == "error":
        title = "Error"
        mode = "error"
    elif phase == "stopped":
        title = "Stopped"
        mode = "stopped"
    elif phase == "scanning":
        title = "Scanning"
        mode = "scanning"
    else:
        title = "Live"
        mode = "waiting"

    components.html(
        f"""
        <style>
          @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500;600&family=IBM+Plex+Sans:wght@500;600&display=swap');
          body {{ margin: 0; background: transparent; color: #efeae2;
                 font-family: "IBM Plex Sans", sans-serif; }}
          .rail {{ display: flex; align-items: center; justify-content: space-between;
                   gap: 0.8rem; padding: 0.15rem 0 0.2rem 0; }}
          .left {{ display: flex; align-items: center; gap: 0.55rem; }}
          .dot {{ width: 0.55rem; height: 0.55rem; border-radius: 50%; background: #6d675f; }}
          .dot.on {{ background: #3dbe7a; }}
          .dot.scan {{ background: #d6a24a; }}
          .dot.bad {{ background: #e25b4a; }}
          .phase {{ font-size: 0.78rem; letter-spacing: 0.14em; text-transform: uppercase;
                    color: #b7b0a6; }}
          .count {{ font-family: "IBM Plex Mono", monospace; font-size: 0.92rem; color: #efeae2; }}
          .track {{ height: 2px; background: #2a2c30; margin-top: 0.45rem; overflow: hidden; }}
          .track > span {{ display: block; height: 100%; width: 0%; background: #d6a24a; }}
          .track.scan > span {{ width: 28%; animation: sweep 1.1s linear infinite; }}
          @keyframes sweep {{
            0% {{ transform: translateX(-120%); }}
            100% {{ transform: translateX(420%); }}
          }}
        </style>
        <div class="rail">
          <div class="left">
            <span class="dot {'scan' if mode == 'scanning' else 'on' if mode == 'waiting' else 'bad' if mode == 'error' else ''}"></span>
            <span class="phase" id="phase">{title}</span>
          </div>
          <div class="count" id="count"></div>
        </div>
        <div class="track {'scan' if mode == 'scanning' else ''}" id="track"><span id="fill"></span></div>
        <script>
          const mode = {mode!r};
          const nextTs = {float(next_ts)};
          const poll = {float(view.get("poll_seconds") or POLL_SECONDS)};
          const nextLabel = {next_label!r};
          const detail = {detail!r};
          const count = document.getElementById("count");
          const fill = document.getElementById("fill");
          const phase = document.getElementById("phase");
          const track = document.getElementById("track");
          function tick() {{
            if (mode === "stopped") {{
              count.textContent = "Idle";
              return;
            }}
            if (mode === "error") {{
              count.textContent = detail || "Retrying";
              return;
            }}
            const left = Math.max(0, nextTs - Date.now() / 1000);
            if (mode === "scanning" || left <= 0.35) {{
              phase.textContent = "Scanning";
              count.textContent = {("'Checking position'" if holding else "'Reading market'")};
              track.className = "track scan";
              return;
            }}
            phase.textContent = "Live";
            count.textContent = nextLabel + "  " + Math.ceil(left) + "s";
            track.className = "track";
            const done = Math.max(0, Math.min(1, 1 - left / poll));
            fill.style.width = (done * 100).toFixed(1) + "%";
          }}
          tick();
          setInterval(tick, 200);
        </script>
        """,
        height=52,
    )


def _bar(label, value, tone):
    width = 0 if value is None else max(0, min(100, value * 100))
    return (
        f"<div class='split'><span>{esc(label)}</span><b>{chance(value)}</b></div>"
        f"<div class='meter {tone}'><span style='width:{width:.0f}%'></span></div>"
    )


def _strike_meter(spot, strike):
    if spot is None or strike is None:
        return ""
    span = max(abs(spot - strike) * 1.6, 40)
    pos = 50 + ((spot - strike) / span) * 50
    pos = max(4, min(96, pos))
    gap = spot - strike
    gap_text = "at the target" if abs(gap) < 1 else (
        f"${gap:,.0f} above" if gap > 0 else f"${abs(gap):,.0f} below"
    )
    return (
        "<div class='split'><span>BTC vs target</span><b>" + esc(gap_text) + "</b></div>"
        "<div class='strike'>"
        f"<span class='mark' style='left:{pos:.1f}%'></span>"
        "<span class='goal'></span>"
        "</div>"
        "<div class='split muted'><span>Down</span><span>Target</span><span>Up</span></div>"
    )


def _short_reason(action):
    text = (action.get("thinking") or "").strip()
    if not text:
        return ""
    sentence = text.split(". ")[0].rstrip(".")
    return f"<div class='think'>{esc(sentence)}.</div>"


def render_live_card(view):
    snapshot = view["snapshot"]
    action = view.get("action") or {}
    holding = view.get("holding")
    locked = view.get("locked")
    tone = esc(action.get("tone", "wait"))
    head = (
        f"<div class='desk {tone}'>"
        "<div class='kicker'>Action</div>"
        f"<div class='action {tone}'>{esc(action.get('label', 'WAIT'))}</div>"
        + _short_reason(action)
    )
    if snapshot is None:
        return head + "</div>"

    mins = snapshot.get("mins_left")
    if locked and holding is None:
        prior = view.get("prior_trade") or {}
        extra = (
            "<div class='quote'>"
            f"<div><span>Window</span><b>{'n/a' if mins is None else f'{mins:.1f}m'}</b></div>"
        )
        if prior.get("pnl") is not None:
            extra += (
                f"<div><span>Side</span><b>{esc(prior.get('side'))}</b></div>"
                f"<div><span>Sold</span><b>{money(prior.get('exit_price'))}</b></div>"
                f"<div><span>Made</span><b>{signed(prior.get('pnl'))}</b></div>"
            )
        return head + extra + "</div></div>"
    if holding is not None:
        bid = holding.get("bid")
        mark = None if bid is None else bid - holding["price"]
        mark_pct = None if bid is None or not holding["price"] else (bid / holding["price"] - 1) * 100
        mark_tone = "flat" if mark is None else "up" if mark > 0 else "down" if mark < 0 else "flat"
        p_up = snapshot.get("p_up")
        p_down = None if p_up is None else 1.0 - p_up
        mark_text = signed(mark)
        if mark_pct is not None:
            mark_text += f"  {mark_pct:+.0f}%"
        return (
            head
            + "<div class='quote'>"
            + f"<div><span>Side</span><b>{esc(holding['side'])}</b></div>"
            + f"<div><span>Entry</span><b>{money(holding['price'])}</b></div>"
            + f"<div><span>Bid</span><b>{money(bid)}</b></div>"
            + f"<div><span>Mark</span><b class='{mark_tone}'>{mark_text}</b></div>"
            + "</div>"
            + _bar("Model Up", p_up, "up")
            + _bar("Model Down", p_down, "down")
            + "<div class='quote'>"
            + f"<div><span>Stop</span><b>{money(holding['stop_price'])}</b></div>"
            + f"<div><span>Take</span><b>{money(holding['take_price'])}</b></div>"
            + f"<div><span>Window</span><b>{'n/a' if mins is None else f'{mins:.1f}m'}</b></div>"
            + "</div></div>"
        )

    p_up = snapshot.get("p_up")
    p_down = None if p_up is None else 1.0 - p_up
    chart = snapshot.get("chart_side") or "FLAT"
    pattern = snapshot.get("pattern") or "FLAT"
    return (
        head
        + "<div class='quote'>"
        + f"<div><span>Time</span><b>{'n/a' if mins is None else f'{mins:.1f}m'}</b></div>"
        + f"<div><span>Chart</span><b>{esc(chart)}</b></div>"
        + f"<div><span>Pattern</span><b>{esc(pattern)}</b></div>"
        + "<div><span>BTC</span><b>"
        + ("n/a" if snapshot.get("spot") is None else f"{snapshot['spot']:,.0f}")
        + "</b></div>"
        + "<div><span>Target</span><b>"
        + ("n/a" if snapshot.get("strike") is None else f"{snapshot['strike']:,.0f}")
        + "</b></div>"
        + "</div>"
        + _strike_meter(snapshot.get("spot"), snapshot.get("strike"))
        + _bar("Model Up", p_up, "up")
        + _bar("Model Down", p_down, "down")
        + "<div class='quote'>"
        + f"<div><span>Up ask</span><b>{money(snapshot.get('yes_ask'))}</b></div>"
        + f"<div><span>Down ask</span><b>{money(snapshot.get('no_ask'))}</b></div>"
        + "</div></div>"
    )


def trade_values(row):
    cost = float(row["price"]) + float(row["fee"] or 0)
    if pd.isna(row["pnl"]):
        return {
            "status": "open",
            "cost": cost,
            "back": None,
            "made": None,
        }
    if row["exit_price"] is not None and not pd.isna(row["exit_price"]):
        back = float(row["exit_price"]) - float(row["exit_fee"] or 0)
        status = row["exit_reason"] or "SOLD"
    else:
        won = (row["side"] == "UP" and row["result"] == "yes") or (
            row["side"] == "DOWN" and row["result"] == "no"
        )
        back = 1.0 if won else 0.0
        status = "SETTLED WIN" if won else "SETTLED LOSS"
    return {
        "status": status,
        "cost": cost,
        "back": back,
        "made": float(row["pnl"]),
    }


def render_trades(trades):
    if trades.empty:
        return ["<div class='empty'>No paper trades yet.</div>"]
    cards = []
    total = 0.0
    closed = 0
    for row in trades.itertuples(index=False):
        values = trade_values(row._asdict() if hasattr(row, "_asdict") else row)
        when = pd.to_datetime(row.ts, unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%H:%M")
        made = values["made"]
        if made is None:
            made_text = "open"
            tone = "open"
        else:
            total += made
            closed += 1
            made_text = signed(made)
            tone = "win" if made > 0 else "loss"
        back = "n/a" if values["back"] is None else f"${values['back']:.2f}"
        side_tone = "up" if row.side == "UP" else "down"
        cards.append(
            "<div class='blotter'>"
            "<div class='split'>"
            f"<b class='{side_tone}'>{esc(row.side)}</b>"
            f"<span class='made {tone}'>{made_text}</span>"
            "</div>"
            f"<div class='muted'>{when} · {esc(values['status'])}</div>"
            "<div class='quote tight'>"
            f"<div><span>Paid</span><b>${values['cost']:.2f}</b></div>"
            f"<div><span>Back</span><b>{back}</b></div>"
            f"<div><span>Price</span><b>{money(row.price)}</b></div>"
            f"<div><span>Fee</span><b>{money(row.fee)}</b></div>"
            "</div></div>"
        )
    summary = (
        "<div class='desk'>"
        "<div class='kicker'>Total made</div>"
        f"<div class='action {'up' if total > 0 else 'down' if total < 0 else 'wait'}'>"
        f"{signed(total)}</div>"
        f"<div class='muted'>{closed} closed trades</div></div>"
    )
    return [summary, *cards]


def render_history(show):
    rows = []
    for row in show.head(18).itertuples(index=False):
        when = pd.to_datetime(row.ts, unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%H:%M:%S")
        action = {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(row.signal, "PASS")
        tone = "up" if row.signal == "UP" else "down" if row.signal == "DOWN" else "wait"
        model = "" if pd.isna(row.p_up) else f"{row.p_up:.0%}"
        mins = "" if pd.isna(row.mins_left) else f"{row.mins_left:.1f}m"
        rows.append(
            "<div class='hrow'>"
            f"<span>{when}</span><span>{mins}</span><span>{model}</span>"
            f"<b class='{tone}'>{action}</b>"
            "</div>"
        )
    return (
        "<div class='hrow head'><span>Time</span><span>Left</span><span>Up</span><span>Call</span></div>"
        + "".join(rows)
    )


def render_score(windows, view, model_state):
    if not windows:
        body = "<div class='empty'>Scores appear after windows settle.</div>"
    else:
        model = []
        market = []
        for row in windows:
            outcome = 1.0 if row["result"] == "yes" else 0.0
            midpoint = (row["yes_bid"] + row["yes_ask"]) / 2
            model.append((row["p_up"], outcome))
            market.append((midpoint, outcome))
        wins = ""
        if view["closed_trades"]:
            wins = (
                "<div><span>Profitable exits</span>"
                f"<b>{view['wins'] / view['closed_trades']:.0%}</b></div>"
            )
        body = (
            "<div class='quote'>"
            f"<div><span>Windows</span><b>{len(windows)}</b></div>"
            f"<div><span>Model Brier</span><b>{brier(model):.3f}</b></div>"
            f"<div><span>Market Brier</span><b>{brier(market):.3f}</b></div>"
            f"<div><span>Model hit</span><b>{accuracy(model):.0%}</b></div>"
            + wins
            + "</div>"
            "<div class='muted'>Lower Brier is better.</div>"
        )
    live = "trained" if model_state.get("active") else "baseline"
    return (
        body
        + f"<div class='muted train'>Training: {esc(model_state.get('reason', 'not trained yet'))}</div>"
        + f"<div class='muted'>Live model: {live}</div>"
    )


st.set_page_config(
    page_title="KXBTC desk",
    layout="centered",
    initial_sidebar_state="collapsed",
)
st.markdown(
    """
    <style>
      @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500;600&family=IBM+Plex+Sans:wght@400;500;600&display=swap');
      html, body, .stApp { background: #0b0c0e; color: #efeae2; }
      .stApp { font-family: "IBM Plex Sans", sans-serif; }
      .block-container { max-width: 460px; padding-top: 1.3rem; padding-bottom: 2.2rem; }
      header, .stAppHeader, [data-testid="stHeader"], [data-testid="stToolbar"],
      [data-testid="stDecoration"], footer { display: none !important; }
      .brand { display: flex; justify-content: space-between; align-items: flex-end;
               margin-bottom: 0.9rem; }
      .brand h1 { font-size: 1.35rem; letter-spacing: 0.08em; margin: 0; font-weight: 600; }
      .brand span { color: #d6a24a; }
      .brand p { margin: 0.15rem 0 0 0; color: #8d877e; font-size: 0.82rem; }
      .paper { border: 1px solid #3a3428; color: #d6a24a; font-size: 0.72rem;
               letter-spacing: 0.12em; padding: 0.2rem 0.45rem; }
      div[data-testid="stMetricValue"] { font-family: "IBM Plex Mono", monospace; font-size: 1.2rem; }
      div[data-testid="stMetricLabel"] { color: #8d877e; }
      .stCheckbox label, .stNumberInput label { color: #b7b0a6 !important; font-size: 0.8rem !important; }
      label[data-baseweb="checkbox"] > span:first-child {
        background-color: #d6a24a !important;
        border-color: #d6a24a !important;
      }
      .stNumberInput input { background: #141518 !important; color: #efeae2 !important;
                             border-color: #2c2e33 !important; font-family: "IBM Plex Mono", monospace; }
      .stButton button { border-radius: 2px !important; border: 1px solid #2c2e33 !important;
                         background: #141518 !important; color: #efeae2 !important; }
      .stButton button[kind="primary"] { background: #efeae2 !important; color: #0b0c0e !important;
                                        border-color: #efeae2 !important; }
      button[data-baseweb="tab"] { color: #8d877e !important; font-family: "IBM Plex Sans", sans-serif; }
      button[data-baseweb="tab"][aria-selected="true"] { color: #efeae2 !important; }
      .desk { border-top: 2px solid #d6a24a; background: #121316; padding: 0.95rem 1rem 1rem 1rem;
              margin: 0.35rem 0 0.7rem 0; }
      .desk.up { border-top-color: #3dbe7a; }
      .desk.down { border-top-color: #e25b4a; }
      .desk.hold { border-top-color: #d6a24a; }
      .desk.sell { border-top-color: #e25b4a; }
      .kicker { color: #8d877e; font-size: 0.7rem; letter-spacing: 0.16em; text-transform: uppercase; }
      .action { font-family: "IBM Plex Mono", monospace; font-size: 2.15rem; font-weight: 600;
                letter-spacing: 0.04em; margin-top: 0.15rem; }
      .action.up { color: #3dbe7a; }
      .action.down { color: #e25b4a; }
      .action.hold { color: #d6a24a; }
      .action.sell { color: #e25b4a; }
      .action.wait { color: #efeae2; }
      .think, .muted, .empty { color: #8d877e; font-size: 0.86rem; margin-top: 0.3rem; }
      .quote { display: grid; grid-template-columns: 1fr 1fr; gap: 0.55rem 0.8rem; margin-top: 0.85rem; }
      .quote.tight { margin-top: 0.55rem; }
      .quote span { display: block; color: #8d877e; font-size: 0.68rem; letter-spacing: 0.12em;
                    text-transform: uppercase; }
      .quote b { font-family: "IBM Plex Mono", monospace; font-size: 1.02rem; font-weight: 500; }
      .quote b.up, .up { color: #3dbe7a; }
      .quote b.down, .down { color: #e25b4a; }
      .split { display: flex; justify-content: space-between; color: #cfc8bd; font-size: 0.86rem;
               margin-top: 0.7rem; }
      .split b { font-family: "IBM Plex Mono", monospace; font-weight: 500; }
      .meter, .strike { height: 3px; background: #2a2c30; margin-top: 0.35rem; position: relative; }
      .meter span { display: block; height: 100%; }
      .meter.up span { background: #3dbe7a; }
      .meter.down span { background: #e25b4a; }
      .strike .mark { position: absolute; top: -4px; width: 2px; height: 11px; background: #efeae2; }
      .strike .goal { position: absolute; left: 50%; top: -4px; width: 2px; height: 11px; background: #d6a24a; }
      .blotter { border-top: 1px solid #24262b; padding: 0.75rem 0 0.2rem 0; }
      .made { font-family: "IBM Plex Mono", monospace; font-weight: 600; }
      .made.win { color: #3dbe7a; }
      .made.loss { color: #e25b4a; }
      .made.open { color: #d6a24a; }
      .hrow { display: grid; grid-template-columns: 1.2fr 0.7fr 0.6fr 0.9fr; gap: 0.3rem;
              padding: 0.38rem 0; border-bottom: 1px solid #1c1e22; font-family: "IBM Plex Mono", monospace;
              font-size: 0.8rem; }
      .hrow.head { color: #8d877e; font-family: "IBM Plex Sans", sans-serif; font-size: 0.7rem;
                   letter-spacing: 0.1em; text-transform: uppercase; }
      .hrow b.wait { color: #b7b0a6; font-weight: 500; }
      .train { margin-top: 0.8rem; }
      .statline { display: flex; justify-content: space-between; margin: 0.2rem 0 0.7rem 0; }
      .statline div span { display: block; color: #8d877e; font-size: 0.7rem; letter-spacing: 0.12em;
                           text-transform: uppercase; }
      .statline div b { font-family: "IBM Plex Mono", monospace; font-size: 1.25rem; font-weight: 500; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    """
    <div class="brand">
      <div>
        <h1>KXBTC <span>15M</span></h1>
        <p>Paper desk beside Kalshi</p>
      </div>
      <div class="paper">PAPER</div>
    </div>
    """,
    unsafe_allow_html=True,
)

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
        "Stop %",
        min_value=1.0,
        step=1.0,
        key="stop_pct",
        disabled=not st.session_state.stop_on,
    )
with right:
    st.checkbox("Take profit", key="take_on")
    st.number_input(
        "Take %",
        min_value=1.0,
        step=1.0,
        key="take_pct",
        disabled=not st.session_state.take_on,
    )

start_col, stop_col, apply_col = st.columns(3)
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
if apply_col.button("Apply", use_container_width=True):
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
    )
    conn.close()

if "autostarted" not in st.session_state:
    st.session_state.autostarted = True
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
    )
    conn.close()
    start_collector()


@st.fragment(run_every=2)
def live_panel():
    conn = connect(ROOT / "btc15m.db")
    apply_exit_settings(conn)
    view = latest_live(conn)
    model_state = load_model(conn)
    windows = window_rows(conn)
    snapshots = pd.read_sql_query(
        "SELECT * FROM snapshots ORDER BY ts DESC LIMIT 200", conn
    )
    trades = pd.read_sql_query("SELECT * FROM paper_trades ORDER BY ts DESC", conn)
    open_trades = pd.read_sql_query(
        "SELECT ticker, ts FROM paper_trades WHERE pnl IS NULL", conn
    )
    closed_tickers = set(
        pd.read_sql_query(
            "SELECT ticker FROM paper_trades WHERE pnl IS NOT NULL", conn
        )["ticker"]
    )
    conn.close()

    pnl_tone = "up" if view["paper_pnl"] > 0 else "down" if view["paper_pnl"] < 0 else ""
    st.markdown(
        "<div class='statline'>"
        f"<div><span>Paper P&L</span><b class='{pnl_tone}'>{signed(view['paper_pnl'])}</b></div>"
        f"<div><span>Closed</span><b>{int(view['closed_trades'])}</b></div>"
        "</div>",
        unsafe_allow_html=True,
    )

    running = (
        collector_running() or view.get("heartbeat_fresh")
    ) and view["status"] != "stopped"
    render_scan_strip(view, running)

    live_tab, trades_tab, score_tab, history_tab = st.tabs(
        ["Live", "Trades", "Score", "History"]
    )

    with live_tab:
        st.markdown(render_live_card(view), unsafe_allow_html=True)

    with trades_tab:
        for block in render_trades(trades):
            st.markdown(block, unsafe_allow_html=True)

    with score_tab:
        st.markdown(render_score(windows, view, model_state), unsafe_allow_html=True)

    with history_tab:
        show = hide_held_predictions(snapshots, open_trades, closed_tickers)
        if show.empty:
            st.markdown("<div class='empty'>No snapshots yet.</div>", unsafe_allow_html=True)
        else:
            st.markdown(render_history(show), unsafe_allow_html=True)


live_panel()
