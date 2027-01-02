"""Compact local panel for watching the bot next to Kalshi.

  python -m kalshi_btc
      Starts the panel, scanner, paper trading, and training.
"""

import calendar
import html
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kalshi_btc import broker
from kalshi_btc.autotrade import KalshiError, check_key
from kalshi_btc import config
from kalshi_btc.config import POLL_SECONDS
from kalshi_btc.changelog import ensure_logs, recent
from kalshi_btc.db import connect, load_epoch
from kalshi_btc.live import latest_live
from kalshi_btc.runner import running as collector_running
from kalshi_btc.runner import start as start_collector
from kalshi_btc.runner import stop as stop_collector
from kalshi_btc.scalp import pnl_if_sold
from kalshi_btc.learn import load_rule, review_time, review_votes, voter_record
from kalshi_btc.panel import buy_checks, score_report, today_stats
from kalshi_btc.shadow import rule_label
from kalshi_btc.score import accuracy, brier
from kalshi_btc.settings import apply_exit_settings, load_exit_settings, save_exit_settings
from kalshi_btc.trade_log import paper_exit_detail
from kalshi_btc.train import load_model

ROOT = Path(__file__).resolve().parent


def money(value):
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def quote(value):
    """Contract price, keeping Kalshi's tenth-of-a-cent steps when present."""
    if value is None:
        return "n/a"
    return f"{value:.2f}" if abs(value * 100 - round(value * 100)) < 1e-6 else f"{value:.3f}"


def take_text(value):
    if value is None:
        return "off"
    # Contracts never trade at $1.00, so this exit can only happen at settlement.
    return "at close" if value >= 1 else money(value)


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
    extra = ""
    marker = "Would pick "
    if marker in text:
        extra = "<div class='think'>" + esc(text[text.index(marker):].split(". ")[0].rstrip(".")) + ".</div>"
    return f"<div class='think'>{esc(sentence)}.</div>" + extra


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
        if bid is not None and bid <= 0:
            bid = None
        count = holding.get("count") or 1
        mark = None if bid is None else count * (bid - holding["price"])
        mark_pct = None if bid is None or not holding["price"] else (bid / holding["price"] - 1) * 100
        mark_tone = "flat" if mark is None else "up" if mark > 0 else "down" if mark < 0 else "flat"
        p_up = holding.get("kalshi_up")
        p_down = None if p_up is None else 1.0 - p_up
        mark_text = signed(mark)
        if mark_pct is not None:
            mark_text += f"  {mark_pct:+.0f}%"
        paid = holding.get("paid")
        return (
            head
            + "<div class='quote'>"
            + f"<div><span>Side</span><b>{esc(holding['side'])}</b></div>"
            + f"<div><span>Entry</span><b>{quote(holding['price'])}</b></div>"
            + f"<div><span>Sell now</span><b>{quote(bid)}</b></div>"
            + f"<div><span>Mark</span><b class='{mark_tone}'>{mark_text}</b></div>"
            + "</div>"
            + "<div class='quote'>"
            + f"<div><span>Contracts</span><b>{count}</b></div>"
            + f"<div><span>Paid</span><b>{'n/a' if paid is None else f'${paid:.2f}'}</b></div>"
            + f"<div><span>Buy-in</span><b>${(holding.get('budget') or paid or 0):.0f}</b></div>"
            + "</div>"
            + _bar("Kalshi Up", p_up, "up")
            + _bar("Kalshi Down", p_down, "down")
            + "<div class='quote'>"
            + f"<div><span>Stop</span><b>{'off' if holding['stop_price'] is None else money(holding['stop_price'])}</b></div>"
            + (
                f"<div><span>Floor</span><b>{money(holding['floor_price'])}</b></div>"
                if holding.get("floor_price") is not None
                else f"<div><span>Take</span><b>{take_text(holding['take_price'])}</b></div>"
            )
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
        + f"<div><span>Up ask</span><b>{quote(snapshot.get('yes_ask'))}</b></div>"
        + f"<div><span>Down ask</span><b>{quote(snapshot.get('no_ask'))}</b></div>"
        + f"<div><span>Next buy-in</span><b>${view.get('buy_in', 5):.0f}</b></div>"
        + "</div></div>"
    )


def render_goal(stats):
    """Today's results against the goal: win often, and trade most windows."""

    def cell(label, value, note="", tone=""):
        return (
            f"<div><span>{esc(label)}</span><b class='{tone}'>{esc(value)}</b>"
            f"<i>{esc(note)}</i></div>"
        )

    pnl = stats["pnl"]
    streak = stats["streak"]
    used = stats["stop_used"]
    limit = stats["stop_limit"]
    width = 0 if not limit else min(100, used / limit * 100)
    stopped = bool(limit) and used >= limit
    return (
        "<div class='statline goal-stats'>"
        + cell("Win rate", chance(stats["win_rate"]), f"{stats['wins']} of {stats['closed']} today")
        + cell("Traded", chance(stats["traded_share"]), f"{stats['traded']} of {stats['windows']} windows")
        + cell(
            "Streak",
            "0" if not streak else f"{abs(streak)} {'won' if streak > 0 else 'lost'}",
            "in a row",
            "up" if streak > 0 else "down" if streak < 0 else "",
        )
        + cell("Today P&L", signed(pnl), "paper", "up" if pnl > 0 else "down" if pnl < 0 else "")
        + "</div><div class='stop-use'>"
        f"<div class='split muted'><span>{'Daily stop reached, buys are paused' if stopped else 'Daily stop used'}</span>"
        f"<span>${used:.2f} of ${limit:.0f}</span></div>"
        f"<div class='meter down'><span style='width:{width:.0f}%'></span></div></div>"
    )


def render_checks(checks):
    if not checks:
        return ""
    rows = "".join(
        f"<div class='check {'ok' if passed else 'no'}'>"
        f"<span>{'&#10003;' if passed else '&#10007;'} {esc(label)}</span><b>{esc(detail)}</b></div>"
        for label, passed, detail in checks
    )
    missing = sum(not passed for _label, passed, _detail in checks)
    title = "Ready to buy" if not missing else f"Waiting on {missing} of {len(checks)}"
    return f"<div class='checks'><div class='kicker'>{title}</div>{rows}</div>"


def trade_values(row):
    count = row.get("contracts")
    if count is None or (isinstance(count, float) and pd.isna(count)):
        count = 1
    count = max(1, int(count))
    cost = float(row["price"]) * count + float(row["fee"] or 0)
    if pd.isna(row["pnl"]):
        return {
            "status": "open",
            "cost": cost,
            "back": None,
            "made": None,
        }
    if row["exit_price"] is not None and not pd.isna(row["exit_price"]):
        exit_price = float(row["exit_price"])
        back = exit_price * count - float(row["exit_fee"] or 0)
        status = row["exit_reason"] or "SOLD"
    else:
        won = (row["side"] == "UP" and row["result"] == "yes") or (
            row["side"] == "DOWN" and row["result"] == "no"
        )
        exit_price = 1.0 if won else 0.0
        back = exit_price * count
        status = "SETTLED WIN" if won else "SETTLED LOSS"
    return {
        "exit": exit_price,
        "status": status,
        "cost": cost,
        "back": back,
        "made": float(row["pnl"]),
    }


def return_pct(made, cost, digits=0):
    if not cost:
        return "n/a"
    text = f"{made / cost * 100:+.{digits}f}%"
    return "0%" if float(text[:-1]) == 0 else text


def tone_for(made):
    return "win" if made > 0 else "loss" if made < 0 else ""


PT = ZoneInfo("America/Los_Angeles")


def trade_day(row):
    stamp = row.ts
    if hasattr(row, "exit_ts") and not pd.isna(row.exit_ts):
        stamp = row.exit_ts
    elif isinstance(row, dict) and row.get("exit_ts") is not None:
        stamp = row["exit_ts"]
    return pd.to_datetime(stamp, unit="s", utc=True).tz_convert(PT).date()


def today_pt():
    return datetime.now(PT).date()


def day_label(day):
    return day.strftime("%b %d")


def daily_totals(trades):
    groups = {}
    if trades.empty:
        return groups
    for row in trades.itertuples(index=False):
        if pd.isna(row.pnl):
            continue
        groups.setdefault(trade_day(row), []).append(float(row.pnl))
    return {
        day: {
            "pnl": sum(pnls),
            "closed": len(pnls),
            "won": sum(pnl > 0 for pnl in pnls),
        }
        for day, pnls in groups.items()
    }


def render_days(trades, year, month):
    totals = daily_totals(trades)
    today = today_pt()
    weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(year, month)
    month_pnl = 0.0
    month_closed = 0
    cells = [
        "<div class='calhead'>"
        + "".join(f"<span>{name}</span>" for name in ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"))
        + "</div><div class='cal'>"
    ]
    for week in weeks:
        for day_num in week:
            if day_num == 0:
                cells.append("<div class='day blank'></div>")
                continue
            day = datetime(year, month, day_num).date()
            info = totals.get(day)
            classes = ["day"]
            if day == today:
                classes.append("today")
            body = f"<span class='num'>{day_num}</span>"
            if info:
                month_pnl += info["pnl"]
                month_closed += info["closed"]
                tone = "up" if info["pnl"] > 0 else "down" if info["pnl"] < 0 else "flat"
                classes.append(tone)
                body += f"<b class='{tone}'>{signed(info['pnl'])}</b>"
            cells.append(f"<div class='{' '.join(classes)}'>{body}</div>")
    cells.append("</div>")
    month_tone = "up" if month_pnl > 0 else "down" if month_pnl < 0 else "wait"
    summary = (
        "<div class='statline'>"
        f"<div><span>Month P&L</span><b class='{month_tone}'>{signed(month_pnl)}</b></div>"
        f"<div><span>Closed</span><b>{month_closed}</b></div>"
        "</div>"
    )
    if not totals:
        return summary + "".join(cells) + "<div class='empty'>Daily totals appear after a trade closes.</div>"
    return summary + "".join(cells)


def render_trades(trades):
    if trades.empty:
        return ["<div class='empty'>No paper trades yet.</div>"]
    cards = []
    total = 0.0
    spent = 0.0
    closed = 0
    won = 0
    lost = 0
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
            spent += values["cost"]
            closed += 1
            won += made > 0
            lost += made < 0
            made_text = f"{signed(made)} <i>{return_pct(made, values['cost'])}</i>"
            tone = tone_for(made)
        back = "n/a" if values["back"] is None else f"${values['back']:.2f}"
        side_tone = "up" if row.side == "UP" else "down"
        move = ""
        if made is not None:
            change = values["exit"] - float(row.price)
            move = (
                f"<div><span>Exit price</span><b>{money(values['exit'])}</b></div>"
                f"<div><span>Price change</span><b class='made {tone_for(change)}'>"
                f"{return_pct(change, float(row.price))}</b></div>"
            )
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
            f"<div><span>Entry price</span><b>{money(row.price)}</b></div>"
            f"<div><span>Fee</span><b>{money(row.fee)}</b></div>"
            f"{move}"
            "</div></div>"
        )
    summary = (
        "<div class='desk'>"
        "<div class='kicker'>Total made</div>"
        f"<div class='action {'up' if total > 0 else 'down' if total < 0 else 'wait'}'>"
        f"{signed(total)}</div>"
        f"<div class='muted'>{closed} closed trades</div>{_trade_breakdown(total, spent, won, lost, closed)}</div>"
    )
    return [summary, *cards]


def _trade_breakdown(total, spent, won, lost, closed):
    if not closed:
        return ""
    return (
        "<div class='quote'>"
        f"<div><span>Return on money</span><b class='made {tone_for(total)}'>"
        f"{return_pct(total, spent, 1)}</b></div>"
        f"<div><span>Money put in</span><b>${spent:.2f}</b></div>"
        f"<div><span>Trades won</span><b class='up'>{won / closed:.0%} ({won})</b></div>"
        f"<div><span>Trades lost</span><b class='down'>{lost / closed:.0%} ({lost})</b></div>"
        "</div>"
    )


def render_scalp(trades, quotes, snapshots=None):
    """Show the five dollar tests in one wide board."""
    experiments = (
        (3.0, 1.0, 1.0, "$3 for $1"),
        (4.0, 1.0, 1.0, "$4 for $1"),
        (5.0, 1.0, 1.0, "$5 for $1"),
        (5.0, 2.0, 1.0, "$5 for $2"),
        (5.0, 0.0, 0.0, "$5 rising floor"),
        (5.0, 1.0, 2.0, "$5 for $1, stop $2"),
    )
    tiles = []
    for budget, target, stop_loss, label in experiments:
        if trades.empty or "target" not in trades.columns or "stop_loss" not in trades.columns:
            group = trades.iloc[0:0]
        else:
            group = trades[
                (trades["budget"] == budget)
                & (trades["target"] == target)
                & (trades["stop_loss"] == stop_loss)
            ]
        tiles.append(_scalp_tile(label, group, quotes, snapshots))

    if not trades.empty and "style" in trades.columns:
        trades = trades[~trades["style"].fillna("dollar").isin(["extra", "hold", "reverse"])]
    closed = trades[trades["pnl"].notna()] if not trades.empty and "pnl" in trades.columns else trades.iloc[0:0]
    return (
        "<div class='scalp-board'>"
        "<div class='scalp-head'>"
        "<div><div class='kicker'>Dollar scalp test</div>"
        "<div class='think'>Same buys as the paper desk. Paper totals stay on the other tabs.</div></div>"
        "<div class='scalp-rules'>"
        "<span>$3, $4, $5 sell at +$1 or -$1</span>"
        "<span>$5 aims for +$2, stop -$1</span>"
        "<span>$5 uses the paper rising floor</span>"
        "<span>$5 for $1, stop at -$2</span>"
        "</div></div>"
        f"<div class='scalp-grid'>{''.join(tiles)}</div>"
        "<div class='kicker' style='margin-top:0.9rem'>Closed results</div>"
        f"{_scalp_table(closed)}"
        "</div>"
    )


def render_scalp_extra(trades, quotes, snapshots=None):
    """Condensed PnL grid for the extra stop, take, and entry combinations."""
    if trades.empty or "style" not in trades.columns:
        extras = trades.iloc[0:0]
    else:
        extras = trades[trades["style"].isin(["extra", "hold", "reverse"])]
        if not extras.empty:
            trades = trades[trades["ticker"].isin(set(extras["ticker"]))]
    blocks = [
        "<div class='scalp-board'>",
        "<div class='scalp-head'>",
        "<div><div class='kicker'>Extra scalp results</div>",
        "<div class='think'>Same buys as the paper desk. Each cell shows PnL and the closed win rate.</div></div>",
        "</div>",
    ]
    if extras.empty:
        blocks.append("<div class='empty'>Extra results start on the next paper buy.</div></div>")
        return "".join(blocks)

    blocks.append(_extra_special_table(trades, quotes, snapshots))
    for budget in (3.0, 4.0, 5.0):
        blocks.append(f"<div class='kicker' style='margin-top:0.85rem'>${budget:.0f} in</div>")
        blocks.append("<table class='scalp-table extra-table'><thead><tr><th>Take / stop</th>")
        for stop_loss in (0.5, 1.0, 1.5, 2.0):
            blocks.append(f"<th>-${stop_loss:.2f}</th>")
        blocks.append("</tr></thead><tbody>")
        for target in (0.5, 1.0, 1.5, 2.0):
            blocks.append(f"<tr><td>+${target:.2f}</td>")
            for stop_loss in (0.5, 1.0, 1.5, 2.0):
                group = trades[
                    (trades["budget"] == budget)
                    & (trades["target"] == target)
                    & (trades["stop_loss"] == stop_loss)
                ]
                blocks.append(_extra_pnl_cell(group, quotes, snapshots))
            blocks.append("</tr>")
        blocks.append("</tbody></table>")
    blocks.append("</div>")
    return "".join(blocks)


def _extra_pnl_cell(group, quotes, snapshots):
    if group.empty:
        return "<td>n/a</td>"
    total = 0.0
    closed = 0
    wins = 0
    for row in group.itertuples(index=False):
        if row.pnl is not None and not pd.isna(row.pnl):
            made = float(row.pnl)
            total += made
            closed += 1
            if made > 0:
                wins += 1
            continue
        bid = _scalp_bid(row.ticker, row.side, quotes, snapshots)
        if bid is None:
            continue
        made, _fee = pnl_if_sold(float(row.price), float(row.fee), int(row.count), bid)
        if made is not None:
            banked = float(row.banked) if hasattr(row, "banked") and not pd.isna(getattr(row, "banked", 0)) else 0.0
            total += banked + made
    tone = "up" if total > 0 else "down" if total < 0 else ""
    rate = "n/a" if closed == 0 else f"{wins / closed:.0%}"
    return f"<td class='{tone}'>{signed(total)} <span class='winrate'>{rate}</span></td>"


def _extra_special_table(trades, quotes, snapshots):
    rows = (
        ("hold", "Ride to close"),
        ("reverse", "Calculated reverse"),
    )
    html = [
        "<div class='kicker' style='margin-top:0.7rem'>Hold and reverse</div>",
        "<table class='scalp-table extra-table'><thead><tr><th>Test</th><th>PnL</th><th>Closed</th><th>Win rate</th></tr></thead><tbody>",
    ]
    for style, label in rows:
        group = trades[trades["style"] == style] if "style" in trades.columns else trades.iloc[0:0]
        if group.empty:
            html.append(f"<tr><td>{esc(label)}</td><td>next buy</td><td></td><td></td></tr>")
            continue
        html.append(_special_summary_row(label, group, quotes, snapshots))
    html.append("</tbody></table>")
    html.append(_reverse_detail(trades, quotes, snapshots))
    return "".join(html)


def _closed_stats(group, quotes, snapshots):
    total = 0.0
    closed = 0
    wins = 0
    for row in group.itertuples(index=False):
        if row.pnl is not None and not pd.isna(row.pnl):
            made = float(row.pnl)
            total += made
            closed += 1
            wins += int(made > 0)
            continue
        bid = _scalp_bid(row.ticker, row.side, quotes, snapshots)
        if bid is None:
            continue
        made, _fee = pnl_if_sold(float(row.price), float(row.fee), int(row.count), bid)
        if made is not None:
            banked = float(row.banked) if hasattr(row, "banked") and not pd.isna(getattr(row, "banked", 0)) else 0.0
            total += banked + made
    return total, closed, wins


def _special_summary_row(label, group, quotes, snapshots):
    total, closed, wins = _closed_stats(group, quotes, snapshots)
    tone = "up" if total > 0 else "down" if total < 0 else ""
    rate = "n/a" if closed == 0 else f"{wins / closed:.0%}"
    return (
        f"<tr><td>{esc(label)}</td>"
        f"<td class='{tone}'>{signed(total)}</td>"
        f"<td>{closed}</td><td>{rate}</td></tr>"
    )


def _reverse_detail(trades, quotes, snapshots):
    if trades.empty or "style" not in trades.columns:
        return ""
    group = trades[trades["style"] == "reverse"]
    if group.empty:
        return ""
    closed = group[group["pnl"].notna()]
    flipped = closed[closed["reversed"].fillna(0).astype(int) == 1] if "reversed" in closed.columns else closed.iloc[0:0]
    rode = closed[closed["reversed"].fillna(0).astype(int) == 0] if "reversed" in closed.columns else closed
    hold = trades[trades["style"] == "hold"]
    flip_pnl = float(flipped["pnl"].sum()) if not flipped.empty else 0.0
    ride_pnl = float(rode["pnl"].sum()) if not rode.empty else 0.0
    hold_pnl = float(hold[hold["pnl"].notna()]["pnl"].sum()) if not hold.empty else 0.0
    lines = [
        "<div class='kicker' style='margin-top:0.85rem'>Calculated reverse detail</div>",
        "<div class='muted'>The reverse test is a separate mode. It opens only after the main high-accuracy buy, then flips only if the other side is priced, confirmed, and worth more than holding.</div>",
        "<div class='quote'>",
        f"<div><span>Closed</span><b>{len(closed)}</b></div>",
        f"<div><span>Reversed</span><b>{len(flipped)}</b></div>",
        f"<div><span>Reverse P&L</span><b>{signed(flip_pnl)}</b></div>",
        f"<div><span>Rode without flip</span><b>{len(rode)}</b></div>",
        f"<div><span>Ride P&L</span><b>{signed(ride_pnl)}</b></div>",
        f"<div><span>Ride-to-close P&L</span><b>{signed(hold_pnl)}</b></div>",
        "</div>",
    ]
    if closed.empty:
        return "".join(lines)
    rows = []
    ordered = closed.copy()
    ordered["stamp"] = ordered["exit_ts"].fillna(ordered["ts"])
    ordered = ordered.sort_values("stamp", ascending=False)
    for row in ordered.itertuples(index=False):
        when = pd.to_datetime(row.stamp, unit="s", utc=True).tz_convert("America/Los_Angeles").strftime("%H:%M")
        made = float(row.pnl)
        flipped_text = "yes" if int(getattr(row, "reversed", 0) or 0) else "no"
        rows.append(
            "<tr>"
            f"<td>{when}</td>"
            f"<td>{esc(row.side)}</td>"
            f"<td>{flipped_text}</td>"
            f"<td>${float(row.paid):.2f}</td>"
            f"<td class='{tone_for(made)}'>{signed(made)}</td>"
            f"<td>{esc(row.exit_reason or 'SETTLEMENT')}</td>"
            "</tr>"
        )
    lines.append(
        "<table class='scalp-table'><thead><tr>"
        "<th>Time</th><th>Side</th><th>Flipped</th><th>Paid</th><th>Made</th><th>Exit</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )
    return "".join(lines)


def _scalp_bid(ticker, side, quotes, snapshots):
    for frame in (quotes, snapshots):
        if frame is None or frame.empty or "ticker" not in frame.columns:
            continue
        match = frame[frame["ticker"] == ticker]
        if match.empty:
            continue
        row = match.iloc[0]
        bid = row.yes_bid if side == "UP" else row.no_bid
        if bid is not None and not pd.isna(bid):
            return float(bid)
    return None


def _scalp_tile(label, group, quotes, snapshots):
    closed = group[group["pnl"].notna()] if not group.empty else group
    opened = group[group["pnl"].isna()] if not group.empty else group
    total = float(closed["pnl"].sum()) if not closed.empty else 0.0
    tone = "up" if total > 0 else "down" if total < 0 else ""
    body = (
        f"<div class='kicker'>{esc(label)}</div>"
        f"<div class='pnl {tone}'>{signed(total)}</div>"
        f"<div class='muted'>{len(closed)} closed</div>"
    )
    if not opened.empty:
        row = opened.iloc[0]
        body += _scalp_open_meta(row, quotes, snapshots)
    elif not closed.empty:
        row = closed.iloc[0]
        body += (
            "<div class='scalp-meta'>"
            f"<div><span>Last</span><b class='{tone_for(float(row['pnl']))}'>{signed(float(row['pnl']))}</b></div>"
            f"<div><span>Exit</span><b>{esc(row['exit_reason'] or 'SETTLEMENT')}</b></div>"
            "</div>"
        )
    else:
        body += "<div class='muted'>Waiting for the next paper buy.</div>"
    return f"<div class='scalp-tile {tone}'>{body}</div>"


def _scalp_open_meta(row, quotes, snapshots):
    bid = _scalp_bid(row["ticker"], row["side"], quotes, snapshots)
    made = None
    if bid is not None:
        made, _fee = pnl_if_sold(float(row["price"]), float(row["fee"]), int(row["count"]), bid)
    made_text = "open" if made is None else signed(made)
    made_tone = "" if made is None else tone_for(made)
    style = row["style"] if "style" in row and not pd.isna(row["style"]) else "dollar"
    if style == "floor" or float(row["target"]) == 0:
        stop = "off" if row["stop_price"] is None or pd.isna(row["stop_price"]) else money(row["stop_price"])
        take = "off" if row["take_price"] is None or pd.isna(row["take_price"]) else take_text(row["take_price"])
        floor = "not yet"
        if "peak_bid" in row and row["peak_bid"] is not None and not pd.isna(row["peak_bid"]):
            floor = money(max(0.01, float(row["peak_bid"]) - float(config.FLOOR_GAP)))
        exits = (
            f"<div><span>Stop</span><b>{stop}</b></div>"
            f"<div><span>Take</span><b>{take}</b></div>"
            f"<div><span>Floor</span><b>{floor}</b></div>"
        )
    else:
        take = "at close" if row["take_price"] is None or pd.isna(row["take_price"]) else money(row["take_price"])
        stop = "n/a" if row["stop_price"] is None or pd.isna(row["stop_price"]) else money(row["stop_price"])
        exits = (
            f"<div><span>Sell at</span><b>{take}</b></div>"
            f"<div><span>Stop at</span><b>{stop}</b></div>"
        )
    return (
        "<div class='scalp-meta'>"
        f"<div><span>Paid</span><b>${float(row['paid']):.2f}</b></div>"
        f"<div><span>Now</span><b>{money(bid)}</b></div>"
        f"<div><span>Open</span><b class='{made_tone}'>{made_text}</b></div>"
        f"<div><span>Side</span><b>{esc(row['side'])}</b></div>"
        f"{exits}"
        "</div>"
    )


def _scalp_label(row):
    style = row.style if hasattr(row, "style") and not pd.isna(getattr(row, "style", None)) else "dollar"
    if style == "floor" or float(row.target) == 0:
        return "$5 rising floor"
    label = f"${float(row.budget):.0f} for ${float(row.target):.0f}"
    if float(row.stop_loss) == 2:
        label += ", stop $2"
    return label


def _scalp_back(row):
    reason = row.exit_reason or "SETTLEMENT"
    if row.exit_price is not None and not pd.isna(row.exit_price):
        return float(row.exit_price) * int(row.count) - float(row.exit_fee or 0)
    if reason == "SETTLEMENT":
        won = (row.side == "UP" and row.result == "yes") or (
            row.side == "DOWN" and row.result == "no"
        )
        return float(row.count) if won else 0.0
    return None


def _scalp_table(closed):
    if closed.empty:
        return "<div class='empty'>Closed scalp results will line up here.</div>"
    rows = []
    ordered = closed.copy()
    ordered["stamp"] = ordered["exit_ts"].fillna(ordered["ts"])
    ordered = ordered.sort_values(["stamp", "budget", "target"], ascending=[False, True, True])
    for row in ordered.itertuples(index=False):
        when = pd.to_datetime(row.stamp, unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%H:%M")
        made = float(row.pnl)
        back = _scalp_back(row)
        back_text = "n/a" if back is None else f"${back:.2f}"
        rows.append(
            "<tr>"
            f"<td>{when}</td>"
            f"<td>{esc(_scalp_label(row))}</td>"
            f"<td>{esc(row.side)}</td>"
            f"<td>${float(row.paid):.2f}</td>"
            f"<td>{back_text}</td>"
            f"<td class='{tone_for(made)}'>{signed(made)}</td>"
            f"<td>{esc(row.exit_reason or 'SETTLEMENT')}</td>"
            "</tr>"
        )
    return (
        "<table class='scalp-table'><thead><tr>"
        "<th>Time</th><th>Test</th><th>Side</th><th>Paid</th><th>Back</th><th>Made</th><th>Exit</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _log_lines(title, rows, empty):
    lines = [f"<div class='kicker'>{esc(title)}</div>"]
    if not rows:
        lines.append(f"<div class='empty'>{esc(empty)}</div>")
        return "".join(lines)
    for row in rows:
        when = pd.to_datetime(row["ts"], unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%b %d %H:%M:%S")
        lines.append(
            "<div class='logrow'>"
            f"<span>{when}</span><b>{esc(row['event'])}</b>"
            f"<span>{esc(row['detail'] or '')}</span></div>"
        )
    return "".join(lines)


def render_desk_logs(change_rows, rule_rows, edit_rows, decision_rows):
    decisions = []
    for row in decision_rows:
        edge = "n/a" if row["edge"] is None else f"{row['edge']:.3f}"
        bought = "bought" if row["bought"] else "no buy"
        decisions.append(
            {
                "ts": row["ts"],
                "event": row["signal"] or "SKIP",
                "detail": f"{row['ticker']} edge {edge}, {bought}",
            }
        )
    return (
        _log_lines("Change log", change_rows, "Changes appear after the desk records one.")
        + _log_lines("Rule log", rule_rows, "Rules appear after the desk records one.")
        + _log_lines("Rule decisions", decisions, "Rule decisions appear after the next scan.")
        + _log_lines("Edit log", edit_rows, "Edits appear after a setting changes.")
    )


def render_trade_logs(trades, logs):
    """Closed-trade log lines, including older trades that predate paper_log."""
    logged = {
        (row["ticker"], row["event"])
        for row in logs
        if row["event"] in ("STOP LOSS", "TAKE PROFIT", "SETTLEMENT")
    }
    rows = []
    for row in logs:
        when = pd.to_datetime(row["ts"], unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%H:%M:%S")
        rows.append((row["ts"], when, row["event"], row["detail"] or ""))
    for row in trades.itertuples(index=False):
        if pd.isna(row.pnl):
            continue
        event = row.exit_reason or "SETTLEMENT"
        if (row.ticker, event) in logged:
            continue
        stamp = row.exit_ts if hasattr(row, "exit_ts") and not pd.isna(row.exit_ts) else row.ts
        when = pd.to_datetime(stamp, unit="s", utc=True).tz_convert(
            "America/Los_Angeles"
        ).strftime("%H:%M:%S")
        rows.append((stamp, when, event, paper_exit_detail(row._asdict())))
    rows.sort(key=lambda item: item[0], reverse=True)
    if not rows:
        return "<div class='empty'>Trade logs appear after a buy or sell.</div>"
    lines = [
        "<div class='logrow head'><span>Time</span><span>Event</span><span>Detail</span></div>"
    ]
    for _stamp, when, event, detail in rows[:24]:
        tone = "up" if event in ("BUY", "TAKE PROFIT") else "down" if event == "STOP LOSS" else "wait"
        lines.append(
            "<div class='logrow'>"
            f"<span>{when}</span><b class='{tone}'>{esc(event)}</b>"
            f"<span>{esc(detail)}</span></div>"
        )
    return "".join(lines)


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


def _score_body(windows, closed=0, wins=0, pnl=None, empty="Scores appear after windows settle."):
    if not windows:
        body = f"<div class='empty'>{empty}</div>"
    else:
        model = []
        market = []
        for row in windows:
            outcome = 1.0 if row["result"] == "yes" else 0.0
            midpoint = (row["yes_bid"] + row["yes_ask"]) / 2
            model.append((row["p_up"], outcome))
            market.append((midpoint, outcome))
        extra = ""
        if closed:
            extra = (
                "<div><span>Profitable exits</span>"
                f"<b>{wins / closed:.0%}</b></div>"
            )
        if pnl is not None:
            extra += (
                "<div><span>Paper P&L</span>"
                f"<b>{signed(pnl)}</b></div>"
            )
        body = (
            "<div class='quote'>"
            f"<div><span>Windows</span><b>{len(windows)}</b></div>"
            f"<div><span>Model Brier</span><b>{brier(model):.3f}</b></div>"
            f"<div><span>Market Brier</span><b>{brier(market):.3f}</b></div>"
            f"<div><span>Model hit</span><b>{accuracy(model):.0%}</b></div>"
            + extra
            + "</div>"
            "<div class='muted'>Lower Brier is better.</div>"
        )
    return body


def _review_html(review):
    if not review:
        return ""

    def money(item):
        return f"${item['pnl']:.2f} from {item['trades']} buys"

    return (
        "<div class='muted train'>Buy-rule review, first buy held to settlement after fees</div>"
        f"<div class='muted'>High-accuracy buy: {money(review['safe'])}</div>"
        f"<div class='muted'>Old band: {money(review['v2'])}</div>"
        f"<div class='muted'>Separate price test: {money(review['v3'])}</div>"
        f"<div class='muted'>Later {review['later_windows']} windows, high-accuracy buy: {money(review['later_safe'])}</div>"
        f"<div class='muted'>Later {review['later_windows']} windows, old band: {money(review['later_v2'])}</div>"
        f"<div class='muted'>Later {review['later_windows']} windows, price test: {money(review['later_v3'])}</div>"
        f"<div class='muted'>{esc(review['verdict'])}</div>"
    )


def render_score(
    windows,
    view,
    model_state,
    review=None,
    votes=None,
    voters=None,
    last_review=None,
    time_rule=None,
    shadow=None,
    v3=None,
    stops=None,
    explore=None,
):
    live = "trained" if model_state.get("active") else "baseline"
    v3_html = ""
    if v3:
        paper = v3.get("paper") or {}
        v3_html = (
            "<div class='kicker'>v3 scores</div>"
            "<div class='muted'>These scores start with the $5 buy-in desk. Earlier scores stay below.</div>"
            + _score_body(
                v3.get("windows") or [],
                paper.get("closed", 0),
                paper.get("wins", 0),
                paper.get("pnl"),
                "v3 scores appear after the next windows settle.",
            )
            + _review_html(v3.get("review"))
            + _shadow_review(v3.get("shadow"))
        )
    earlier = (
        "<div class='kicker train'>Earlier scores</div>"
        + _score_body(windows, view["closed_trades"], view["wins"])
        + f"<div class='muted train'>Training: {esc(model_state.get('reason', 'not trained yet'))}</div>"
        + f"<div class='muted'>Live model: {live}</div>"
        + _review_html(review)
        + _candle_study(model_state)
        + _vote_review(votes, voters, last_review)
        + _time_review(time_rule)
        + _shadow_review(shadow)
        + _stop_notes(stops)
        + _explore_review(explore)
    )
    return v3_html + earlier


def _explore_review(explore):
    if not explore:
        return ""
    lines = [
        "<div class='muted train'>Training buys, separate from today's main P&L. These open when the main rule skips.</div>",
        (
            f"<div class='muted'>Closed training buys: {explore.get('closed', 0)}. "
            f"Open training buys: {explore.get('open', 0)}.</div>"
        ),
    ]
    if not explore.get("rules"):
        lines.append(
            "<div class='muted'>Training buys start on the next skipped window that still clears a nearby rule.</div>"
        )
        return "".join(lines)
    for item in explore.get("rules") or []:
        rate = "n/a" if item.get("win_rate") is None else f"{item['win_rate']:.0%}"
        lines.append(
            f"<div class='muted'>{item['label']}: {item['trades']} closed, "
            f"win rate {rate}, ${item['pnl']:.2f}, {item['open']} open</div>"
        )
    return "".join(lines)


def _stop_notes(stops):
    if not stops:
        return ""
    lines = [
        "<div class='muted train'>Theoretical stops, recorded only. Paper trades still hold to settlement.</div>",
        (
            f"<div class='muted'>Scored hold paths: {stops.get('scored', 0)}. "
            f"Older trades without a hold path: {stops.get('missing_path', 0)}.</div>"
        ),
    ]
    if not stops.get("scored"):
        lines.append(
            "<div class='muted'>Stop notes start with the next paper buy. A stop stays off until those notes show it would keep more money.</div>"
        )
        return "".join(lines)
    if not stops.get("ready"):
        lines.append(
            "<div class='muted'>These notes stay data only until more held trades settle.</div>"
        )
    for level in stops.get("levels") or []:
        if not level.get("trades"):
            continue
        lines.append(
            f"<div class='muted'>{level['stop_pct']:.0f}% stop: {level['trades']} trades, "
            f"saved {level['saved']}, sold a bounce-back {level['bounced']}, "
            f"never hit {level['held']}, hold ${level['hold_pnl']:.2f}, "
            f"stop ${level['stop_pnl']:.2f}, difference ${level['net']:.2f}</div>"
        )
    return "".join(lines)


def _shadow_review(shadow):
    if not shadow:
        return ""
    rate = (
        "n/a"
        if not shadow.get("shadow_trades")
        else f"{shadow['shadow_wins'] / shadow['shadow_trades']:.0%}"
    )
    lines = [
        "<div class='muted train'>Skipped-window review, favored pick held to settlement after fees</div>",
        "<div class='muted'>The goal is the highest win rate while still buying in most windows. Another rule goes live only if it buys in at least half of the scored windows and beats the default win rate by 2 points.</div>",
        f"<div class='muted'>Live entry rule: {esc(shadow.get('label') or shadow.get('rule', 'safe90'))}</div>",
        f"<div class='muted'>{esc(shadow.get('reason', ''))}</div>",
        (
            f"<div class='muted'>Late favored picks: {shadow.get('shadow_trades', 0)} settled windows, "
            f"win rate {rate}, ${shadow.get('shadow_pnl', 0):.2f}</div>"
        ),
        (
            f"<div class='muted'>Would-have buys under the live rule: {shadow.get('entry_trades', 0)} "
            f"{'window' if shadow.get('entry_trades', 0) == 1 else 'windows'}, "
            f"${shadow.get('entry_pnl', 0):.2f}</div>"
        ),
        (
            f"<div class='muted'>Skipped high-chance prices: {shadow.get('miss_trades', 0)} "
            f"{'window' if shadow.get('miss_trades', 0) == 1 else 'windows'}, "
            f"${shadow.get('miss_pnl', 0):.2f}</div>"
        ),
    ]
    ranked = sorted(
        (shadow.get("scores") or {}).items(),
        key=lambda item: (
            item[1].get("win_rate") or 0,
            item[1].get("pnl") or 0,
            item[1].get("trades") or 0,
        ),
        reverse=True,
    )
    shown = [item for item in ranked if (item[1].get("trades") or 0) > 0][:8]
    live_rule = shadow.get("rule")
    if live_rule and live_rule not in {rule for rule, _item in shown} and live_rule in (shadow.get("scores") or {}):
        shown.append((live_rule, shadow["scores"][live_rule]))
    for rule, item in shown:
        rule_rate = "n/a" if item.get("win_rate") is None else f"{item['win_rate']:.0%}"
        lines.append(
            f"<div class='muted'>{rule_label(rule)}: {item['trades']} buys, "
            f"win rate {rule_rate}, ${item['pnl']:.2f}</div>"
        )
    for row in shadow.get("recent") or []:
        if row.get("why"):
            lines.append(f"<div class='muted'>{esc(row['why'])}</div>")
        elif row.get("best_side"):
            ask = "n/a" if row.get("best_ask") is None else (
                f"{row['best_ask']:.3f}" if abs(row["best_ask"] * 100 - round(row["best_ask"] * 100)) > 1e-9 else f"{row['best_ask']:.2f}"
            )
            chance = "n/a" if row.get("best_chance") is None else f"{row['best_chance']:.0%}"
            lines.append(
                f"<div class='muted'>Open window peak so far {esc(row['best_side'])} at {ask}, "
                f"chance {chance}, skip: {esc(row.get('skip_reason') or '')}</div>"
            )
    return "".join(lines)


def _time_review(time_rule):
    if not time_rule:
        return ""
    lines = [
        "<div class='muted train'>Time-in-window review</div>",
        f"<div class='muted'>Live time rule: {esc(time_rule.get('rule', 'flat'))}</div>",
        f"<div class='muted'>{esc(time_rule.get('reason', ''))}</div>",
    ]
    later = time_rule.get("later_scores") or {}
    for rule, label in (("flat", "same 5% edge"), ("early8", "8% edge before 10 minutes left")):
        item = later.get(rule)
        if not item:
            continue
        rate = "n/a" if item.get("win_rate") is None else f"{item['win_rate']:.0%}"
        lines.append(
            f"<div class='muted'>Later {label}: {item['trades']} trades, "
            f"win rate {rate}, ${item['pnl']:.2f}</div>"
        )
    return "".join(lines)


def _vote_review(votes, voters, last_review):
    if not votes:
        return ""
    lines = [
        "<div class='muted train'>Vote review of closed paper trades</div>",
        f"<div class='muted'>Live vote rule: {esc(votes.get('rule', 'price'))}</div>",
        f"<div class='muted'>{esc(votes.get('reason', ''))}</div>",
    ]
    later = votes.get("later_scores") or {}
    for rule in ("price", "agree2", "chart", "candle", "trend"):
        item = later.get(rule)
        if not item:
            continue
        rate = "n/a" if item.get("win_rate") is None else f"{item['win_rate']:.0%}"
        lines.append(
            f"<div class='muted'>Later {rule}: {item['trades']} trades, "
            f"win rate {rate}, ${item['pnl']:.2f}</div>"
        )
    for item in voters or []:
        lines.append(
            f"<div class='muted'>{esc(item['voter'])} agreed on {item['trades']} closed trades, "
            f"win rate {item['win_rate']:.0%}, ${item['pnl']:.2f}</div>"
        )
    if last_review:
        lines.append(f"<div class='muted'>Last trade: {esc(last_review)}</div>")
    return "".join(lines)


def _candle_study(model_state):
    study = model_state.get("candle_study") or []
    if not study:
        return ""
    lines = ["<div class='muted train'>Later-window candle readings</div>"]
    for item in study[:8]:
        lines.append(
            f"<div class='muted'>{esc(item['name'])} {esc(item['side'])}: "
            f"{item['windows']} windows, settled up {item['up_rate']:.0%}</div>"
        )
    return "".join(lines)


def render_auto_page():
    """Controls for letting the bot buy and sell on a Kalshi account."""
    conn = connect(ROOT / "btc15m.db")
    settings = broker.load_broker(conn)
    env = settings["env"]
    trades = pd.read_sql_query(
        "SELECT * FROM live_trades WHERE env = ? ORDER BY ts DESC", conn, params=(env,)
    )
    log = conn.execute(
        "SELECT ts, event, ticker, detail FROM live_log WHERE env = ? ORDER BY id DESC LIMIT 12",
        (env,),
    ).fetchall()
    today = broker.today_pnl(conn, env)
    held = broker.open_live_trade(conn, env)
    conn.close()

    status = "ON" if settings["armed"] else "OFF"
    tone = "up" if settings["armed"] else "wait"
    st.markdown(
        "<div class='desk'>"
        f"<div class='kicker'>{env.title()} auto trading</div>"
        f"<div class='action {tone}'>{status}</div>"
        "<div class='think'>The paper desk keeps running either way, so you can compare.</div>"
        "<div class='quote'>"
        f"<div><span>Today</span><b>{signed(today)}</b></div>"
        f"<div><span>Holding</span><b>{'none' if held is None else esc(held['side']) + ' @ ' + money(held['price'])}</b></div>"
        f"<div><span>Contracts</span><b>{settings['contracts']}</b></div>"
        f"<div><span>Daily loss limit</span><b>${settings['daily_loss']:.2f}</b></div>"
        "</div></div>",
        unsafe_allow_html=True,
    )
    if settings["traded_since"]:
        st.markdown(
            f"<div class='muted'>Auto trading switched itself off: {esc(settings['traded_since'])}</div>",
            unsafe_allow_html=True,
        )

    st.markdown("<div class='kicker'>Account</div>", unsafe_allow_html=True)
    env_choice = st.radio(
        "Account type",
        ["demo", "live"],
        index=0 if env == "demo" else 1,
        horizontal=True,
        format_func=lambda value: "Demo (fake money)" if value == "demo" else "Live (real money)",
        disabled=settings["armed"],
    )
    key_id = st.text_input("API key ID", value=settings["key_id"], disabled=settings["armed"])
    key_path = st.text_input(
        "Private key file on this PC",
        value=settings["key_path"],
        placeholder=r"C:\Users\you\kalshi-key.key",
        disabled=settings["armed"],
    )
    st.markdown(
        "<div class='muted'>Create the key on Kalshi under Account &amp; security, API Keys. "
        "Demo keys come from demo.kalshi.co and are separate from live keys. "
        "The key file stays on this PC and is never uploaded.</div>",
        unsafe_allow_html=True,
    )

    st.markdown("<div class='kicker'>Limits</div>", unsafe_allow_html=True)
    left, middle, right = st.columns(3)
    contracts = left.number_input(
        "Contracts per trade", min_value=1, max_value=50, value=settings["contracts"],
        disabled=settings["armed"],
    )
    max_price = middle.number_input(
        "Most to pay per contract", min_value=0.05, max_value=0.99, step=0.01,
        value=settings["max_price"], disabled=settings["armed"],
        help="The bot skips a buy that costs more than this.",
    )
    daily_loss = right.number_input(
        "Daily loss limit ($)", min_value=0.5, step=0.5, value=settings["daily_loss"],
        disabled=settings["armed"],
        help="New buys stop for the day once today's losses reach this.",
    )
    save_col, check_col = st.columns(2)
    if save_col.button("Save", use_container_width=True, disabled=settings["armed"]):
        conn = connect(ROOT / "btc15m.db")
        broker.save_broker(
            conn, env=env_choice, key_id=key_id.strip(), key_path=key_path.strip(),
            contracts=int(contracts), max_price=float(max_price), daily_loss=float(daily_loss),
        )
        conn.close()
        st.rerun()
    if check_col.button("Check key", use_container_width=True):
        try:
            balance = check_key(env_choice, key_id.strip(), key_path.strip())
            st.success(f"Connected to the {env_choice} account. Balance ${balance:.2f}.")
        except Exception as exc:
            st.error(f"Could not connect: {exc}")

    st.markdown("<div class='kicker'>Switch</div>", unsafe_allow_html=True)
    if settings["armed"]:
        if st.button("Turn auto trading off", use_container_width=True, type="primary"):
            conn = connect(ROOT / "btc15m.db")
            broker.disarm(conn)
            conn.close()
            st.rerun()
        st.markdown(
            "<div class='muted'>Turning off stops new buys. A contract you already hold "
            "is still sold at your stop or take profit, or held to settlement.</div>",
            unsafe_allow_html=True,
        )
    else:
        confirm = True
        if env == "live":
            confirm = st.checkbox("I understand this places real orders with real money.")
        ready = bool(settings["key_id"] and settings["key_path"])
        if st.button(
            "Turn auto trading on", use_container_width=True, type="primary",
            disabled=not (ready and confirm),
        ):
            try:
                check_key(settings["env"], settings["key_id"], settings["key_path"])
            except (KalshiError, OSError, ValueError) as exc:
                st.error(f"Key check failed, auto trading stays off: {exc}")
            else:
                conn = connect(ROOT / "btc15m.db")
                broker.arm(conn)
                conn.close()
                st.rerun()
        if not ready:
            st.markdown("<div class='muted'>Save an API key ID and key file first.</div>", unsafe_allow_html=True)

    if not trades.empty:
        closed = trades[trades["pnl"].notna()]
        total = float(closed["pnl"].sum()) if not closed.empty else 0.0
        st.markdown(
            "<div class='statline'>"
            f"<div><span>Auto P&L</span><b>{signed(total)}</b></div>"
            f"<div><span>Closed</span><b>{len(closed)}</b></div></div>",
            unsafe_allow_html=True,
        )
        for row in trades.head(10).itertuples(index=False):
            made = "open" if pd.isna(row.pnl) else signed(row.pnl)
            tone = "open" if pd.isna(row.pnl) else tone_for(row.pnl)
            st.markdown(
                "<div class='blotter'><div class='split'>"
                f"<b class='{'up' if row.side == 'UP' else 'down'}'>{esc(row.side)}</b>"
                f"<span class='made {tone}'>{made}</span></div>"
                f"<div class='muted'>{esc(row.ticker)} · {row.count} @ {money(row.price)}"
                f"{'' if pd.isna(row.pnl) else ' · ' + esc(row.exit_reason)}</div></div>",
                unsafe_allow_html=True,
            )
    if log:
        lines = []
        for row in log:
            when = pd.to_datetime(row["ts"], unit="s", utc=True).tz_convert("America/Los_Angeles")
            lines.append(
                f"<div class='hrow'><span>{when.strftime('%H:%M:%S')}</span>"
                f"<span>{esc(row['event'])}</span><b class='wait'>{esc(row['detail'])}</b></div>"
            )
        st.markdown(
            "<div class='hrow head'><span>Time</span><span>Event</span><span>Detail</span></div>"
            + "".join(lines),
            unsafe_allow_html=True,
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
      .block-container { max-width: 1180px; padding-top: 1.3rem; padding-bottom: 2.2rem; }
      .narrow-panel { max-width: 460px; }
      .brand, .statline, div[data-testid="stRadio"],
      div[data-testid="stHorizontalBlock"],
      div[data-testid="stNumberInput"],
      div[data-testid="stSelectbox"] { max-width: 460px; }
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
      .scalp-board { margin-top: 0.2rem; }
      .scalp-head { display: flex; justify-content: space-between; gap: 1rem; align-items: flex-end;
                    border-top: 2px solid #d6a24a; background: #121316; padding: 0.85rem 1rem; }
      .scalp-rules { display: flex; flex-wrap: wrap; gap: 0.4rem; justify-content: flex-end; }
      .scalp-rules span { border: 1px solid #2c2e33; color: #cfc8bd; font-size: 0.72rem;
                          padding: 0.22rem 0.45rem; }
      .scalp-grid { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 0.55rem;
                    margin-top: 0.7rem; }
      .scalp-tile { background: #121316; border-top: 2px solid #3a3428; padding: 0.75rem 0.7rem 0.8rem; }
      .scalp-tile.up { border-top-color: #3dbe7a; }
      .scalp-tile.down { border-top-color: #e25b4a; }
      .scalp-tile .kicker { min-height: 2.1rem; }
      .scalp-tile .pnl { font-family: "IBM Plex Mono", monospace; font-size: 1.45rem; font-weight: 600;
                         margin-top: 0.25rem; }
      .scalp-tile .pnl.up { color: #3dbe7a; }
      .scalp-tile .pnl.down { color: #e25b4a; }
      .scalp-meta { display: grid; grid-template-columns: 1fr 1fr; gap: 0.4rem 0.5rem; margin-top: 0.65rem; }
      .scalp-meta span { display: block; color: #8d877e; font-size: 0.62rem; letter-spacing: 0.08em;
                         text-transform: uppercase; }
      .scalp-meta b { font-family: "IBM Plex Mono", monospace; font-size: 0.86rem; font-weight: 500; }
      .scalp-table { width: 100%; border-collapse: collapse; margin-top: 0.45rem; }
      .scalp-table th { color: #8d877e; font-size: 0.66rem; letter-spacing: 0.08em; text-transform: uppercase;
                        text-align: left; font-weight: 500; padding: 0.35rem 0.3rem; }
      .scalp-table td { font-family: "IBM Plex Mono", monospace; font-size: 0.78rem; padding: 0.42rem 0.3rem;
                        border-top: 1px solid #1c1e22; }
      .scalp-table td.up { color: #3dbe7a; }
      .scalp-table td.down { color: #e25b4a; }
      .extra-table td, .extra-table th { text-align: right; }
      .extra-table td:first-child, .extra-table th:first-child { text-align: left; }
      .extra-table .winrate { color: #8d877e; font-size: 0.7rem; margin-left: 0.35rem; }
      @media (max-width: 980px) {
        .scalp-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      }
      @media (max-width: 720px) {
        .scalp-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        .scalp-head { display: block; }
        .scalp-rules { justify-content: flex-start; margin-top: 0.6rem; }
      }
      .blotter { border-top: 1px solid #24262b; padding: 0.75rem 0 0.2rem 0; }
      .made { font-family: "IBM Plex Mono", monospace; font-weight: 600; }
      .made.win { color: #3dbe7a; }
      .made.loss { color: #e25b4a; }
      .made.open { color: #d6a24a; }
      .made i { font-style: normal; font-weight: 500; margin-left: 0.6rem; min-width: 3.2rem;
                display: inline-block; text-align: right; }
      .hrow { display: grid; grid-template-columns: 1.2fr 0.7fr 0.6fr 0.9fr; gap: 0.3rem;
              padding: 0.38rem 0; border-bottom: 1px solid #1c1e22; font-family: "IBM Plex Mono", monospace;
              font-size: 0.8rem; }
      .hrow.head { color: #8d877e; font-family: "IBM Plex Sans", sans-serif; font-size: 0.7rem;
                   letter-spacing: 0.1em; text-transform: uppercase; }
      .hrow b.wait { color: #b7b0a6; font-weight: 500; }
      .logrow { display: grid; grid-template-columns: 4.4rem 6.2rem 1fr; gap: 0.35rem;
                padding: 0.42rem 0; border-bottom: 1px solid #1c1e22;
                font-family: "IBM Plex Mono", monospace; font-size: 0.74rem; }
      .logrow.head { color: #8d877e; font-family: "IBM Plex Sans", sans-serif; font-size: 0.7rem;
                     letter-spacing: 0.1em; text-transform: uppercase; }
      .logrow span:last-child { color: #cfc8bd; line-height: 1.35; }
      .calhead, .cal { display: grid; grid-template-columns: repeat(7, 1fr); gap: 0.28rem; }
      .calhead { margin: 0.55rem 0 0.3rem 0; }
      .calhead span { color: #8d877e; font-size: 0.62rem; letter-spacing: 0.08em;
                      text-transform: uppercase; text-align: center; }
      .day { min-height: 3.15rem; background: #121316; padding: 0.28rem 0.2rem 0.32rem 0.28rem; }
      .day.blank { background: transparent; }
      .day.today { outline: 1px solid #d6a24a; }
      .day .num { display: block; color: #8d877e; font-size: 0.68rem; }
      .day b { display: block; margin-top: 0.35rem; font-family: "IBM Plex Mono", monospace;
               font-size: 0.68rem; font-weight: 600; }
      .day b.up { color: #3dbe7a; }
      .day b.down { color: #e25b4a; }
      .day b.flat { color: #b7b0a6; }
      .train { margin-top: 0.8rem; }
      .statline { display: flex; justify-content: space-between; margin: 0.2rem 0 0.7rem 0; }
      .statline div span { display: block; color: #8d877e; font-size: 0.7rem; letter-spacing: 0.12em;
                           text-transform: uppercase; }
      .statline div b { font-family: "IBM Plex Mono", monospace; font-size: 1.25rem; font-weight: 500; }
      .goal-stats div i { display: block; color: #8d877e; font-size: 0.7rem; font-style: normal; }
      .goal-stats div b { font-size: 1.1rem; white-space: nowrap; }
      .stop-use { max-width: 460px; margin-bottom: 0.7rem; }
      .checks { margin-top: 0.9rem; }
      .check { display: flex; justify-content: space-between; gap: 0.8rem;
               padding: 0.28rem 0; font-size: 0.85rem; border-bottom: 1px solid #2a2c30; }
      .check b { font-family: "IBM Plex Mono", monospace; font-weight: 500; font-size: 0.78rem; }
      .check.ok span { color: #3dbe7a; }
      .check.no span { color: #e25b4a; }
      [data-stale="true"] { opacity: 1 !important; transition: none !important; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    """
    <div class="brand">
      <div>
        <h1>KXBTC <span>15M</span></h1>
        <p>High-accuracy paper desk</p>
      </div>
      <div class="paper">PAPER</div>
    </div>
    """,
    unsafe_allow_html=True,
)

conn = connect(ROOT / "btc15m.db")
saved_stop, saved_take, saved_floor, saved_gap = load_exit_settings(conn)
auto_on = broker.load_broker(conn)["armed"]
auto_env = broker.load_broker(conn)["env"]
conn.close()

page = st.radio(
    "Page",
    ["Predictor", "Kalshi auto"],
    horizontal=True,
    label_visibility="collapsed",
    key="page",
)
st.markdown(
    f"<div class='muted'>{'Auto trading is on for the ' + auto_env + ' account.' if auto_on else 'Auto trading is off. The Predictor page is paper only.'}</div>",
    unsafe_allow_html=True,
)
if page == "Kalshi auto":
    render_auto_page()
    st.stop()

if "stop_on" not in st.session_state:
    st.session_state.stop_on = saved_stop is not None
    st.session_state.take_on = saved_take is not None
    st.session_state.stop_pct = 20.0 if saved_stop is None else float(saved_stop)
    st.session_state.take_pct = 20.0 if saved_take is None else float(saved_take)
if "floor_on" not in st.session_state:
    st.session_state.floor_on = bool(saved_floor)
    st.session_state.floor_gap = float(saved_gap)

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
st.checkbox("Rising floor", key="floor_on")
st.number_input(
    "Floor gap",
    min_value=0.01,
    max_value=0.50,
    step=0.01,
    format="%.2f",
    key="floor_gap",
    disabled=not st.session_state.floor_on,
    help="After take profit, the floor stays this far under the highest sell price.",
)

start_col, stop_col, apply_col = st.columns(3)
if start_col.button("Start", use_container_width=True, type="primary"):
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
        st.session_state.floor_on,
        st.session_state.floor_gap,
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
        st.session_state.floor_on,
        st.session_state.floor_gap,
    )
    conn.close()

if "autostarted" not in st.session_state:
    st.session_state.autostarted = True
    conn = connect(ROOT / "btc15m.db")
    save_exit_settings(
        conn,
        st.session_state.stop_pct if st.session_state.stop_on else None,
        st.session_state.take_pct if st.session_state.take_on else None,
        st.session_state.floor_on,
        st.session_state.floor_gap,
    )
    conn.close()
    start_collector()


@st.fragment(run_every=2)
def live_panel():
    conn = connect(ROOT / "btc15m.db")
    ensure_logs(conn)
    apply_exit_settings(conn)
    view = latest_live(conn)
    model_state = load_model(conn)
    stats = today_stats(conn)
    checks = buy_checks(conn, view)
    change_rows = recent(conn, "change")
    rule_rows = recent(conn, "rule")
    edit_rows = recent(conn, "edit")
    decision_rows = conn.execute(
        """
        SELECT ts, ticker, signal, edge, bought
        FROM decision_log
        ORDER BY id DESC
        LIMIT 30
        """
    ).fetchall()
    last = conn.execute(
        "SELECT why FROM trade_reviews ORDER BY ts DESC LIMIT 1"
    ).fetchone()
    last_review = None if last is None else last["why"]
    snapshots = pd.read_sql_query(
        "SELECT * FROM snapshots ORDER BY ts DESC LIMIT 200", conn
    )
    trades = pd.read_sql_query("SELECT * FROM paper_trades ORDER BY ts DESC", conn)
    paper_logs = conn.execute(
        "SELECT ts, ticker, event, detail FROM paper_log ORDER BY id DESC LIMIT 40"
    ).fetchall()
    scalp_trades = pd.read_sql_query(
        "SELECT * FROM scalp_trades ORDER BY ts DESC, budget, target", conn
    )
    epoch = load_epoch(conn)
    scalp_quotes = pd.read_sql_query("SELECT * FROM live_quotes", conn)
    open_trades = pd.read_sql_query(
        "SELECT ticker, ts FROM paper_trades WHERE pnl IS NULL", conn
    )
    closed_tickers = set(
        pd.read_sql_query(
            "SELECT ticker FROM paper_trades WHERE pnl IS NOT NULL", conn
        )["ticker"]
    )
    conn.close()

    today = today_pt()
    if epoch is not None and not scalp_trades.empty:
        scalp_trades = scalp_trades[scalp_trades["ts"] >= epoch]
    st.markdown(render_goal(stats), unsafe_allow_html=True)

    running = (
        collector_running() or view.get("heartbeat_fresh")
    ) and view["status"] != "stopped"
    render_scan_strip(view, running)

    live_tab, trades_tab, scalp_tab, days_tab, score_tab, history_tab = st.tabs(
        ["Live", "Trades", "Scalp", "Days", "Score", "History"]
    )

    with live_tab:
        st.markdown(
            "<div class='narrow-panel'>" + render_live_card(view) + render_checks(checks) + "</div>",
            unsafe_allow_html=True,
        )

    with trades_tab:
        day_options = ["Today", "All"]
        if not trades.empty:
            seen = sorted({trade_day(row) for row in trades.itertuples(index=False)}, reverse=True)
            day_options.extend(day_label(day) for day in seen if day != today)
        chosen = st.selectbox("Day", day_options, key="trade_day")
        shown = trades
        if chosen == "Today":
            shown = trades[trades.apply(trade_day, axis=1).eq(today)] if not trades.empty else trades
        elif chosen != "All":
            shown = trades[
                trades.apply(lambda row: day_label(trade_day(row)) == chosen, axis=1)
            ] if not trades.empty else trades
        for block in render_trades(shown):
            st.markdown(
                "<div class='narrow-panel'>" + block + "</div>",
                unsafe_allow_html=True,
            )

    with scalp_tab:
        main_scalp, extra_scalp = st.tabs(["Main", "Extra"])
        with main_scalp:
            st.markdown(render_scalp(scalp_trades, scalp_quotes, snapshots), unsafe_allow_html=True)
        with extra_scalp:
            st.markdown(
                render_scalp_extra(scalp_trades, scalp_quotes, snapshots),
                unsafe_allow_html=True,
            )

    with days_tab:
        month_keys = {(today.year, today.month)}
        if not trades.empty:
            for row in trades.itertuples(index=False):
                day = trade_day(row)
                month_keys.add((day.year, day.month))
        month_options = sorted(month_keys, reverse=True)
        labels = [f"{calendar.month_name[month]} {year}" for year, month in month_options]
        chosen_month = st.selectbox("Month", labels, key="cal_month_label")
        year, month = month_options[labels.index(chosen_month)]
        st.markdown(
            "<div class='narrow-panel'>" + render_days(trades, year, month) + "</div>",
            unsafe_allow_html=True,
        )

    with history_tab:
        st.markdown(
            "<div class='narrow-panel'>" + render_desk_logs(change_rows, rule_rows, edit_rows, decision_rows) + "</div>",
            unsafe_allow_html=True,
        )
        st.markdown("<div class='narrow-panel'><div class='kicker'>Logs</div>", unsafe_allow_html=True)
        st.markdown(
            "<div class='narrow-panel'>" + render_trade_logs(trades, paper_logs) + "</div>",
            unsafe_allow_html=True,
        )
        show = hide_held_predictions(snapshots, open_trades, closed_tickers)
        if show.empty:
            st.markdown("<div class='narrow-panel empty'>No snapshots yet.</div>", unsafe_allow_html=True)
        else:
            st.markdown(
                "<div class='narrow-panel'>" + render_history(show) + "</div>",
                unsafe_allow_html=True,
            )

    # Drawn last: the first scoring after a window settles takes a few seconds,
    # and the rest of the page should not wait for it.
    with score_tab:
        conn = connect(ROOT / "btc15m.db")
        report = score_report(conn)
        conn.close()
        st.markdown(
            "<div class='narrow-panel'>" + render_score(
                report["windows"],
                view,
                model_state,
                report["review"],
                report["votes"],
                report["voters"],
                last_review,
                report["time_rule"],
                report["shadow"],
                report["v3"],
                report["stops"],
                report["explore"],
            ) + "</div>",
            unsafe_allow_html=True,
        )


live_panel()
