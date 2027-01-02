"""Record the side the desk would have picked, even when it skips the buy.

Skipped windows still settle. Those shadow results are scored after fees,
then used to keep or change the live high-chance entry rule.
"""

import json
import math
from datetime import datetime, timezone

from kalshi_btc import config
from kalshi_btc.changelog import log_rule_if_changed
from kalshi_btc.db import load_epoch, load_score_epoch
from kalshi_btc.fees import taker_fee
from kalshi_btc.gates import favored_side, safe_signal, skip_reason

ENTRY_RULES = {
    "safe90": {"chance": 0.90, "max_mins": 8.0, "label": "90% and 8 minutes"},
    "early95": {
        "chance": 0.90,
        "max_mins": 14.0,
        "early_chance": 0.95,
        "early_after": 8.0,
        "label": "95% early, or 90% with 8 minutes left",
    },
    "late80": {
        "chance": 0.80,
        "max_mins": 14.0,
        "early_chance": 0.95,
        "early_after": 8.0,
        "label": "95% early, or 80% with 8 minutes left",
    },
    "safe85": {"chance": 0.85, "max_mins": 8.0, "label": "85% and 8 minutes"},
    "safe80": {"chance": 0.80, "max_mins": 8.0, "label": "80% and 8 minutes"},
    "ask88": {
        "chance": 0.80,
        "max_mins": 14.0,
        "max_ask": 0.88,
        "require_edge": False,
        "label": "80% and ask at most 88 cents",
    },
}


def _add_experiment_rules():
    """Keep scoring nearby high-chance buys so profit can rise without giving up win rate."""
    extras = {
        "safe95": {"chance": 0.95, "max_mins": 8.0, "label": "95% and 8 minutes"},
        "wide95": {"chance": 0.95, "max_mins": 14.0, "label": "95% and 14 minutes"},
        "late92": {
            "chance": 0.92,
            "max_mins": 14.0,
            "early_chance": 0.95,
            "early_after": 8.0,
            "label": "95% early, or 92% with 8 minutes left",
        },
        "late88": {
            "chance": 0.88,
            "max_mins": 14.0,
            "early_chance": 0.95,
            "early_after": 8.0,
            "label": "95% early, or 88% with 8 minutes left",
        },
        "early97": {
            "chance": 0.90,
            "max_mins": 14.0,
            "early_chance": 0.97,
            "early_after": 8.0,
            "label": "97% early, or 90% with 8 minutes left",
        },
        "mid90": {"chance": 0.90, "max_mins": 10.0, "label": "90% and 10 minutes"},
        "early95ask85": {
            "chance": 0.90,
            "max_mins": 14.0,
            "early_chance": 0.95,
            "early_after": 8.0,
            "max_ask": 0.85,
            "require_edge": False,
            "label": "95% early, or 90% late, ask at most 85 cents",
        },
        "early95ask90": {
            "chance": 0.90,
            "max_mins": 14.0,
            "early_chance": 0.95,
            "early_after": 8.0,
            "max_ask": 0.90,
            "require_edge": False,
            "label": "95% early, or 90% late, ask at most 90 cents",
        },
        "wide95ask90": {
            "chance": 0.95,
            "max_mins": 14.0,
            "max_ask": 0.90,
            "require_edge": False,
            "label": "95% and ask at most 90 cents",
        },
        "early90": {
            "chance": 0.90,
            "max_mins": 14.0,
            "label": "90% any time the ask still pays",
        },
        "safe88": {"chance": 0.88, "max_mins": 8.0, "label": "88% and 8 minutes"},
        "chart_trend80": {
            "chance": 0.90,
            "max_mins": 14.0,
            "alt_chance": 0.80,
            "alt_max_ask": 0.88,
            "alt_require_edge": False,
            "need_chart": True,
            "need_trend": True,
            "label": "90% any time, or 80% when chart and trend agree and ask is at most 88 cents",
        },
        "trend80": {
            "chance": 0.90,
            "max_mins": 14.0,
            "alt_chance": 0.80,
            "alt_max_ask": 0.88,
            "alt_require_edge": False,
            "need_trend": True,
            "label": "90% any time, or 80% when the trend agrees and ask is at most 88 cents",
        },
        "agree88": {
            "chance": 0.80,
            "max_mins": 14.0,
            "min_ask": 0.88,
            "max_ask": 0.95,
            "require_edge": False,
            "label": "80% and Kalshi agrees at 88 to 95 cents",
        },
        "agree85": {
            "chance": 0.80,
            "max_mins": 14.0,
            "min_ask": 0.85,
            "max_ask": 0.95,
            "require_edge": False,
            "label": "80% and Kalshi agrees at 85 to 95 cents",
        },
        "agree90": {
            "chance": 0.80,
            "max_mins": 14.0,
            "min_ask": 0.90,
            "max_ask": 0.95,
            "require_edge": False,
            "label": "80% and Kalshi agrees at 90 to 95 cents",
        },
        "strict88": {
            "chance": 0.85,
            "max_mins": 14.0,
            "min_ask": 0.88,
            "max_ask": 0.95,
            "require_edge": False,
            "label": "85% and Kalshi agrees at 88 to 95 cents",
        },
        "sure95_trend80": {
            "chance": 0.90,
            "max_mins": 14.0,
            "sure_chance": 0.95,
            "sure_margin": 0.0,
            "alt_chance": 0.80,
            "alt_max_ask": 0.88,
            "alt_require_edge": False,
            "need_trend": True,
            "label": "95% when the ask clears the fee, 90% with the full edge, or 80% when the trend agrees and ask is at most 88 cents",
        },
    }
    ENTRY_RULES.update(extras)


_add_experiment_rules()
PROMOTABLE = tuple(ENTRY_RULES)
MIN_SHADOW_WINDOWS = 8
# The goal is the highest win rate while still buying in most windows.
# The default did best on six weeks of Kalshi prices: about 91% wins while
# buying in about two thirds of the windows.
DEFAULT_RULE = "agree88"
# Another rule has to buy in at least this share of the scored windows.
# Without this, a rule that almost never trades wins the ranking.
MIN_TRADE_SHARE = 0.50
# A few lucky wins cannot put a rule live.
MIN_RULE_TRADES = 30
# It also has to beat the default's win rate by this much.
WIN_RATE_LEAD = 0.02


def load_entry_rule(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'entry_rule'"
    ).fetchone()
    if row is None:
        return {
            "rule": DEFAULT_RULE,
            "reason": "using the default buy until enough windows are scored",
        }
    return json.loads(row["value"])


def save_entry_rule(conn, payload):
    previous = load_entry_rule(conn)
    log_rule_if_changed(
        conn,
        "entry rule",
        previous.get("rule", "safe90"),
        payload.get("rule", "safe90"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('entry_rule', ?)",
        (json.dumps(payload),),
    )
    conn.commit()


def rule_limits(rule):
    chosen = ENTRY_RULES.get(rule) or ENTRY_RULES["safe90"]
    return chosen["chance"], chosen["max_mins"]


def scan_limits(rule, mins_left):
    """Return the chance and latest-minute limits for this scan."""
    chosen = ENTRY_RULES.get(rule) or ENTRY_RULES["safe90"]
    chance = chosen["chance"]
    max_mins = chosen["max_mins"]
    early_chance = chosen.get("early_chance")
    early_after = chosen.get("early_after", config.SAFE_MAX_MINUTES_LEFT)
    if early_chance is not None and mins_left is not None and mins_left > early_after + 1e-12:
        chance = early_chance
    return chance, max_mins


def scan_trade(rule, mins_left):
    """Return the full buy limits for this scan."""
    chance, max_mins = scan_limits(rule, mins_left)
    chosen = ENTRY_RULES.get(rule) or ENTRY_RULES["safe90"]
    return {
        "chance": chance,
        "max_mins": max_mins,
        "max_ask": chosen.get("max_ask"),
        "min_ask": chosen.get("min_ask"),
        "require_edge": chosen.get("require_edge", True),
        "alt_chance": chosen.get("alt_chance"),
        "alt_max_ask": chosen.get("alt_max_ask"),
        "alt_require_edge": chosen.get("alt_require_edge", False),
        "need_chart": chosen.get("need_chart", False),
        "need_trend": chosen.get("need_trend", False),
        "margin": None,
    }


def buy_limits(
    rule,
    mins_left,
    p_up=None,
    yes_ask=None,
    no_ask=None,
    spot=None,
    strike=None,
    chart_side=None,
    trend=None,
):
    """Use the lower chance only when the chart and trend confirm that side."""
    trade = scan_trade(rule, mins_left)
    pick = favored_side(p_up, yes_ask, no_ask, spot, strike)
    sure = (ENTRY_RULES.get(rule) or {}).get("sure_chance")
    if sure is not None and pick is not None and pick["chance"] + 1e-12 >= sure:
        # A near-certain side rarely sells at a 5-cent discount. It still has
        # to clear the ask and the fee.
        trade["margin"] = ENTRY_RULES[rule]["sure_margin"]
    alt = trade.get("alt_chance")
    if (
        alt is not None
        and pick is not None
        and pick["chance"] + 1e-12 < trade["chance"]
        and pick["chance"] + 1e-12 >= alt
        and (not trade.get("need_trend") or trend == pick["side"])
        and (not trade.get("need_chart") or chart_side == pick["side"])
    ):
        trade = dict(trade)
        trade["chance"] = alt
        trade["max_ask"] = trade.get("alt_max_ask")
        trade["require_edge"] = trade.get("alt_require_edge", False)
    return trade


def rule_label(rule):
    chosen = ENTRY_RULES.get(rule) or ENTRY_RULES["safe90"]
    return chosen.get("label", rule)


def _ask_text(ask):
    if ask is None:
        return "n/a"
    if abs(ask * 100 - round(ask * 100)) > 1e-9:
        return f"{ask:.3f}"
    return f"{ask:.2f}"


def _pnl(side, ask, result):
    fee = taker_fee(ask)
    if fee is None or side not in ("UP", "DOWN") or result not in ("yes", "no"):
        return None
    if ask is None or not 0 < ask < 1:
        return None
    won = (side == "UP" and result == "yes") or (side == "DOWN" and result == "no")
    return (1.0 if won else 0.0) - ask - fee


def _field(snap, name):
    if hasattr(snap, "get"):
        return snap.get(name)
    return snap[name] if name in snap.keys() else None


def _spread_ok(snap):
    spreads = []
    for bid_key, ask_key in (("yes_bid", "yes_ask"), ("no_bid", "no_ask")):
        bid = _field(snap, bid_key)
        ask = _field(snap, ask_key)
        if bid is None or ask is None or not (0 < bid < 1 and 0 < ask < 1):
            continue
        spreads.append(ask - bid)
    return (not spreads) or max(spreads) <= config.MAX_SPREAD + 1e-12


def record_shadow(conn, ticker, snap, live_side=None, min_chance=None, max_mins=None, rule=None):
    """Keep the favored pick for this window, even when the desk skips."""
    pick = favored_side(
        snap.get("p_up"),
        snap.get("yes_ask"),
        snap.get("no_ask"),
        snap.get("spot"),
        snap.get("strike"),
    )
    if pick is None or snap.get("mins_left") is None:
        return None
    if not config.MIN_MINUTES_LEFT <= snap["mins_left"] <= config.MAX_MINUTES_LEFT:
        return None
    if pick["ask"] is None or not 0 < pick["ask"] < 1:
        return None
    trade = (
        buy_limits(
            rule or "safe90",
            snap["mins_left"],
            snap.get("p_up"),
            snap.get("yes_ask"),
            snap.get("no_ask"),
            snap.get("spot"),
            snap.get("strike"),
            snap.get("chart_side"),
            snap.get("trend"),
        )
        if rule
        else None
    )
    if trade:
        min_chance, max_mins = trade["chance"], trade["max_mins"]
    reason = skip_reason(
        snap.get("p_up"),
        snap.get("yes_ask"),
        snap.get("no_ask"),
        snap.get("spot"),
        snap.get("strike"),
        snap.get("mins_left"),
        min_chance,
        max_mins,
        margin=None if trade is None else trade["margin"],
        max_ask=None if trade is None else trade["max_ask"],
        require_edge=True if trade is None else trade["require_edge"],
        min_ask=None if trade is None else trade["min_ask"],
    )
    would_side, _edge = safe_signal(
        snap.get("p_up"),
        snap.get("yes_ask"),
        snap.get("no_ask"),
        snap.get("spot"),
        snap.get("strike"),
        snap.get("mins_left"),
        margin=None if trade is None else trade["margin"],
        min_chance=min_chance,
        max_mins=max_mins,
        max_ask=None if trade is None else trade["max_ask"],
        require_edge=True if trade is None else trade["require_edge"],
        min_ask=None if trade is None else trade["min_ask"],
    )
    existing = conn.execute(
        "SELECT * FROM shadow_windows WHERE ticker = ?", (ticker,)
    ).fetchone()
    now = snap.get("ts") or datetime.now(timezone.utc).timestamp()
    miss = (
        pick["on_side"]
        and pick["chance"] + 1e-12 >= config.SAFE_CHANCE
        and pick["edge"] is not None
    )
    if existing is None:
        conn.execute(
            """
            INSERT INTO shadow_windows(
                ticker, ts, first_side, first_chance, first_ask, first_mins,
                best_side, best_chance, best_ask, best_mins, best_edge,
                live_side, live_ask, live_chance, skip_reason,
                entry_side, entry_ask, entry_chance, entry_mins, entry_edge,
                miss_side, miss_ask, miss_chance, miss_mins, miss_edge
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticker,
                now,
                pick["side"],
                pick["chance"],
                pick["ask"],
                snap["mins_left"],
                pick["side"],
                pick["chance"],
                pick["ask"],
                snap["mins_left"],
                pick["edge"],
                live_side if live_side in ("UP", "DOWN") else None,
                pick["ask"] if live_side in ("UP", "DOWN") else None,
                pick["chance"] if live_side in ("UP", "DOWN") else None,
                reason,
                pick["side"] if would_side in ("UP", "DOWN") else None,
                pick["ask"] if would_side in ("UP", "DOWN") else None,
                pick["chance"] if would_side in ("UP", "DOWN") else None,
                snap["mins_left"] if would_side in ("UP", "DOWN") else None,
                pick["edge"] if would_side in ("UP", "DOWN") else None,
                pick["side"] if miss else None,
                pick["ask"] if miss else None,
                pick["chance"] if miss else None,
                snap["mins_left"] if miss else None,
                pick["edge"] if miss else None,
            ),
        )
        return pick

    updates = {}
    if not existing["live_side"] and reason != existing["skip_reason"]:
        updates["skip_reason"] = reason
    best_chance = existing["best_chance"] or 0
    if pick["chance"] > best_chance + 1e-12:
        updates.update(
            {
                "best_side": pick["side"],
                "best_chance": pick["chance"],
                "best_ask": pick["ask"],
                "best_mins": snap["mins_left"],
                "best_edge": pick["edge"],
                "skip_reason": reason,
            }
        )
    if would_side in ("UP", "DOWN") and not existing["entry_side"]:
        updates.update(
            {
                "entry_side": pick["side"],
                "entry_ask": pick["ask"],
                "entry_chance": pick["chance"],
                "entry_mins": snap["mins_left"],
                "entry_edge": pick["edge"],
            }
        )
    if miss and (existing["miss_edge"] is None or pick["edge"] > existing["miss_edge"] + 1e-12):
        updates.update(
            {
                "miss_side": pick["side"],
                "miss_ask": pick["ask"],
                "miss_chance": pick["chance"],
                "miss_mins": snap["mins_left"],
                "miss_edge": pick["edge"],
            }
        )
    if live_side in ("UP", "DOWN") and not existing["live_side"]:
        updates.update(
            {
                "live_side": live_side,
                "live_ask": pick["ask"],
                "live_chance": pick["chance"],
                "skip_reason": "ready",
            }
        )
    if updates:
        sets = ", ".join(f"{key} = ?" for key in updates)
        conn.execute(
            f"UPDATE shadow_windows SET {sets} WHERE ticker = ?",
            (*updates.values(), ticker),
        )
    return pick


def settle_shadows(conn, ticker, result):
    row = conn.execute(
        "SELECT * FROM shadow_windows WHERE ticker = ?", (ticker,)
    ).fetchone()
    if row is None or result not in ("yes", "no"):
        return None
    best_pnl = _pnl(row["best_side"], row["best_ask"], result)
    live_pnl = _pnl(row["live_side"], row["live_ask"], result)
    entry_pnl = _pnl(row["entry_side"], row["entry_ask"], result)
    miss_pnl = _pnl(row["miss_side"], row["miss_ask"], result)
    settled = "Up" if result == "yes" else "Down"
    bits = [
        f"would pick {row['best_side']} at {_ask_text(row['best_ask'])}"
        if row["best_ask"] is not None
        else f"would pick {row['best_side']}",
        f"chance {row['best_chance']:.0%}" if row["best_chance"] is not None else "chance n/a",
        f"{row['best_mins']:.1f} minutes left" if row["best_mins"] is not None else "time n/a",
        f"skip: {row['skip_reason']}",
        f"window settled {settled}",
    ]
    if best_pnl is None:
        bits.append("late-pick P&L unavailable")
    elif best_pnl > 0:
        bits.append(f"that late pick would have made ${best_pnl:.2f}")
    else:
        bits.append(f"that late pick would have lost ${abs(best_pnl):.2f}")
    if row["entry_side"]:
        bits.append(
            f"current rule would have bought {row['entry_side']} at {_ask_text(row['entry_ask'])}"
        )
        if entry_pnl is not None:
            if entry_pnl > 0:
                bits.append(f"that buy would have made ${entry_pnl:.2f}")
            else:
                bits.append(f"that buy would have lost ${abs(entry_pnl):.2f}")
    elif row["miss_side"] and miss_pnl is not None:
        bits.append(
            f"best high-chance price was {row['miss_side']} at {_ask_text(row['miss_ask'])} "
            f"with {row['miss_mins']:.1f} minutes left"
        )
        if miss_pnl > 0:
            bits.append(f"that skipped price would have made ${miss_pnl:.2f}")
        else:
            bits.append(f"that skipped price would have lost ${abs(miss_pnl):.2f}")
    if row["live_side"]:
        bits.append(f"desk bought {row['live_side']}")
    else:
        bits.append("desk skipped the window")
    conn.execute(
        """
        UPDATE shadow_windows
        SET result = ?, best_pnl = ?, live_pnl = ?, entry_pnl = ?, miss_pnl = ?, why = ?
        WHERE ticker = ?
        """,
        (result, best_pnl, live_pnl, entry_pnl, miss_pnl, "; ".join(bits), ticker),
    )
    return best_pnl


def backfill_shadows(conn):
    """Rebuild shadow rows from snapshots already stored since the evaluation epoch."""
    epoch = load_epoch(conn) or 0
    rule = load_entry_rule(conn).get("rule", "safe90")
    marker = conn.execute(
        "SELECT value FROM settings WHERE key = 'shadow_backfill_rule'"
    ).fetchone()
    tickers = [
        row["ticker"]
        for row in conn.execute(
            "SELECT DISTINCT ticker FROM snapshots WHERE ts >= ? AND p_up IS NOT NULL",
            (epoch,),
        )
    ]
    missing = False
    for ticker in tickers:
        shadow = conn.execute(
            "SELECT result FROM shadow_windows WHERE ticker = ?", (ticker,)
        ).fetchone()
        settled = conn.execute(
            "SELECT result FROM results WHERE ticker = ?", (ticker,)
        ).fetchone()
        if shadow is None:
            missing = True
            break
        if settled is not None and settled["result"] in ("yes", "no") and shadow["result"] not in ("yes", "no"):
            missing = True
            break
    if marker is not None and marker["value"] == rule and not missing:
        return
    conn.execute("DELETE FROM shadow_windows WHERE ts >= ?", (epoch,))
    rows = conn.execute(
        """
        SELECT s.*, r.result
        FROM snapshots s
        LEFT JOIN results r ON r.ticker = s.ticker
        WHERE s.ts >= ? AND s.p_up IS NOT NULL
        ORDER BY s.ticker, s.ts, s.id
        """,
        (epoch,),
    ).fetchall()
    results = {}
    for row in rows:
        snap = dict(row)
        min_chance, max_mins = scan_limits(rule, snap.get("mins_left"))
        record_shadow(
            conn,
            snap["ticker"],
            snap,
            live_side=None,
            min_chance=min_chance,
            max_mins=max_mins,
            rule=rule,
        )
        if snap.get("result") in ("yes", "no"):
            results[snap["ticker"]] = snap["result"]
    trades = conn.execute(
        """
        SELECT ticker, side, price, p_side
        FROM paper_trades
        WHERE ts >= ?
        """,
        (epoch,),
    ).fetchall()
    for trade in trades:
        conn.execute(
            """
            UPDATE shadow_windows
            SET live_side = ?, live_ask = ?, live_chance = ?, skip_reason = 'ready'
            WHERE ticker = ?
            """,
            (trade["side"], trade["price"], trade["p_side"], trade["ticker"]),
        )
    for ticker, result in results.items():
        settle_shadows(conn, ticker, result)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('shadow_backfill_rule', ?)",
        (rule,),
    )
    conn.commit()


def _window_snaps(conn, since=0):
    rows = conn.execute(
        """
        SELECT s.ticker, s.ts, s.p_up, s.yes_ask, s.no_ask, s.yes_bid, s.no_bid,
               s.spot, s.strike, s.mins_left, s.chart_side, s.trend, r.result
        FROM snapshots s
        JOIN results r ON r.ticker = s.ticker
        WHERE r.result IN ('yes', 'no')
          AND s.ts >= ?
          AND s.p_up IS NOT NULL
        ORDER BY s.ticker, s.ts, s.id
        """,
        (since,),
    ).fetchall()
    windows = []
    current = None
    bucket = []
    for row in rows:
        if current is None:
            current = row["ticker"]
        if row["ticker"] != current:
            windows.append(bucket)
            bucket = []
            current = row["ticker"]
        bucket.append(row)
    if bucket:
        windows.append(bucket)
    return windows


def _score_rule(windows, rule):
    trades = []
    for snaps in windows:
        for row in snaps:
            mins = row["mins_left"]
            if mins is None or not config.MIN_MINUTES_LEFT <= mins <= config.MAX_MINUTES_LEFT:
                continue
            if not _spread_ok(row):
                continue
            trade = buy_limits(
                rule,
                mins,
                row["p_up"],
                row["yes_ask"],
                row["no_ask"],
                row["spot"],
                row["strike"],
                row["chart_side"] if "chart_side" in row.keys() else None,
                row["trend"] if "trend" in row.keys() else None,
            )
            side, _edge = safe_signal(
                row["p_up"],
                row["yes_ask"],
                row["no_ask"],
                row["spot"],
                row["strike"],
                mins,
                margin=trade["margin"],
                min_chance=trade["chance"],
                max_mins=trade["max_mins"],
                max_ask=trade["max_ask"],
                require_edge=trade["require_edge"],
                min_ask=trade["min_ask"],
            )
            if side not in ("UP", "DOWN"):
                continue
            ask = row["yes_ask"] if side == "UP" else row["no_ask"]
            pnl = _pnl(side, ask, row["result"])
            if pnl is None:
                continue
            trades.append(pnl)
            break
    wins = sum(1 for pnl in trades if pnl > 0)
    return {
        "trades": len(trades),
        "wins": wins,
        "win_rate": (wins / len(trades)) if trades else None,
        "pnl": sum(trades) if trades else 0.0,
    }


def score_shadow_since(conn, since):
    """Score stored windows from `since` onward, without changing the live rule."""
    windows = _window_snaps(conn, since or 0)
    later = windows[len(windows) // 2 :] if windows else []
    scores = {rule: _score_rule(windows, rule) for rule in ENTRY_RULES}
    later_scores = {rule: _score_rule(later, rule) for rule in ENTRY_RULES}
    current = load_entry_rule(conn)
    chosen = current.get("rule", "safe90")
    if chosen not in ENTRY_RULES:
        chosen = "safe90"
    shadows = conn.execute(
        """
        SELECT * FROM shadow_windows
        WHERE ts >= ?
        ORDER BY ts DESC
        """,
        (since or 0,),
    ).fetchall()
    closed = [row for row in shadows if row["result"] in ("yes", "no") and row["best_pnl"] is not None]
    wins = sum(1 for row in closed if row["best_pnl"] > 0)
    entries = [row for row in shadows if row["result"] in ("yes", "no") and row["entry_pnl"] is not None]
    entry_wins = sum(1 for row in entries if row["entry_pnl"] > 0)
    misses = [
        row
        for row in shadows
        if row["result"] in ("yes", "no") and row["miss_pnl"] is not None and not row["entry_side"]
    ]
    return {
        "rule": chosen,
        "label": rule_label(chosen),
        "reason": current.get("reason", ""),
        "scores": scores,
        "later_scores": later_scores,
        "settled_windows": len(windows),
        "shadow_trades": len(closed),
        "shadow_wins": wins,
        "shadow_pnl": sum(row["best_pnl"] for row in closed) if closed else 0.0,
        "entry_trades": len(entries),
        "entry_wins": entry_wins,
        "entry_pnl": sum(row["entry_pnl"] for row in entries) if entries else 0.0,
        "miss_trades": len(misses),
        "miss_pnl": sum(row["miss_pnl"] for row in misses) if misses else 0.0,
        "recent": [dict(row) for row in shadows[:6]],
    }


def min_trades(windows):
    """Trades a rule needs before it can go live on this many scored windows."""
    return max(MIN_RULE_TRADES, math.ceil(MIN_TRADE_SHARE * (windows or 0)))


def _beats_default(rule, scores, later_scores):
    """True when the win rate is clearly higher, and holds on the later windows."""
    for table, lead in ((scores, WIN_RATE_LEAD), (later_scores, 0.0)):
        rate = (table.get(rule) or {}).get("win_rate")
        default = (table.get(DEFAULT_RULE) or {}).get("win_rate")
        if rate is None or (default is not None and rate + 1e-12 < default + lead):
            return False
    return True


def pick_entry_rule(scores, later_scores, windows):
    """Pick the highest win rate among rules that buy in most windows."""
    eligible = [
        rule
        for rule in PROMOTABLE
        if rule != DEFAULT_RULE
        and (scores.get(rule) or {}).get("trades", 0) >= min_trades(windows)
        and _beats_default(rule, scores, later_scores)
    ]
    if not eligible:
        return DEFAULT_RULE, (
            f"no frequent rule beats the default's win rate by {WIN_RATE_LEAD:.0%} "
            f"on the {windows} scored windows: {rule_label(DEFAULT_RULE)}"
        )
    best = max(eligible, key=lambda rule: (scores[rule]["win_rate"], scores[rule]["trades"]))
    return best, (
        f"{rule_label(best)} won {scores[best]['win_rate']:.0%} of {scores[best]['trades']} buys, "
        f"ahead of {rule_label(DEFAULT_RULE)}"
    )


def ranking_since(conn):
    """Rank the live buy on the current evaluation, not on older silent windows."""
    return load_score_epoch(conn) or load_epoch(conn) or 0


def _ranking_windows(conn):
    since = ranking_since(conn)
    windows = _window_snaps(conn, since)
    if len(windows) >= MIN_SHADOW_WINDOWS or since == 0:
        return windows
    return _window_snaps(conn, 0)


def settled_key(conn):
    """Changes whenever a window settles or a paper trade closes."""
    results = conn.execute(
        "SELECT COUNT(*), MAX(settled_ts) FROM results WHERE result IN ('yes', 'no')"
    ).fetchone()
    closed = conn.execute("SELECT COUNT(*) FROM paper_trades WHERE pnl IS NOT NULL").fetchone()
    return (*results, closed[0])


def review_if_settled(conn, last_key):
    """Rescore the rules only after something settles. Returns the key to pass next time."""
    key = settled_key(conn)
    if key != last_key:
        review_shadow(conn)
    return key


def review_shadow(conn):
    """Score the live rule and the nearby experiments, then keep the best win rate."""
    backfill_shadows(conn)
    epoch = load_epoch(conn) or 0
    windows = _ranking_windows(conn)
    later = windows[len(windows) // 2 :] if windows else []
    scores = {rule: _score_rule(windows, rule) for rule in ENTRY_RULES}
    later_scores = {rule: _score_rule(later, rule) for rule in ENTRY_RULES}
    current = load_entry_rule(conn)
    chosen = current.get("rule", "safe90")
    if chosen not in ENTRY_RULES:
        chosen = "safe90"
    reason = "still scoring skipped windows before changing the entry rule"
    if len(windows) >= MIN_SHADOW_WINDOWS:
        chosen, reason = pick_entry_rule(scores, later_scores, len(windows))
    payload = {
        "rule": chosen,
        "reason": reason,
        "scores": scores,
        "later_scores": later_scores,
        "settled_windows": len(windows),
    }
    save_entry_rule(conn, payload)
    shadows = conn.execute(
        """
        SELECT * FROM shadow_windows
        WHERE ts >= ?
        ORDER BY ts DESC
        """,
        (epoch,),
    ).fetchall()
    closed = [row for row in shadows if row["result"] in ("yes", "no") and row["best_pnl"] is not None]
    wins = sum(1 for row in closed if row["best_pnl"] > 0)
    entries = [row for row in shadows if row["result"] in ("yes", "no") and row["entry_pnl"] is not None]
    entry_wins = sum(1 for row in entries if row["entry_pnl"] > 0)
    misses = [
        row
        for row in shadows
        if row["result"] in ("yes", "no") and row["miss_pnl"] is not None and not row["entry_side"]
    ]
    return {
        "rule": chosen,
        "label": rule_label(chosen),
        "reason": reason,
        "scores": scores,
        "later_scores": later_scores,
        "settled_windows": len(windows),
        "shadow_trades": len(closed),
        "shadow_wins": wins,
        "shadow_pnl": sum(row["best_pnl"] for row in closed) if closed else 0.0,
        "entry_trades": len(entries),
        "entry_wins": entry_wins,
        "entry_pnl": sum(row["entry_pnl"] for row in entries) if entries else 0.0,
        "miss_trades": len(misses),
        "miss_pnl": sum(row["miss_pnl"] for row in misses) if misses else 0.0,
        "recent": [dict(row) for row in shadows[:6]],
    }
