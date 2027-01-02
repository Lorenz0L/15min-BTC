"""Compare the old band, the price test, and the high-accuracy buy.

Each rule gets the first snapshot in the buy window that would have
triggered it, the same way the live scanner waits for a buy. The simulated
buy is held to settlement, after the estimated fee.
"""

from kalshi_btc.config import (
    EDGE_MARGIN,
    MAX_MINUTES_LEFT,
    MAX_PROB,
    MIN_MINUTES_LEFT,
    MIN_PROB,
)
from kalshi_btc.fees import taker_fee
from kalshi_btc.gates import priced_signal, safe_signal
from kalshi_btc.predictor import high_confidence_side

LATER_WINDOWS = 16
MIN_LATER_TRADES = 8


def _v2_signal(row):
    p_up = row["p_up"]
    if p_up is None:
        return "SKIP"
    if MIN_PROB <= p_up <= MAX_PROB:
        return "UP"
    p_down = 1.0 - p_up
    if MIN_PROB <= p_down <= MAX_PROB:
        return "DOWN"
    high = high_confidence_side(
        p_up,
        max_prob=MAX_PROB,
        chart_side=row["chart_side"] if "chart_side" in row.keys() else None,
        pattern=row["pattern"] if "pattern" in row.keys() else None,
        spot=row["spot"],
        strike=row["strike"],
    )
    return high or "SKIP"


def _v3_signal(row):
    return priced_signal(row["p_up"], row["yes_ask"], row["no_ask"], EDGE_MARGIN)[0]


def _safe_pick(row):
    from kalshi_btc.shadow import scan_trade

    trade = scan_trade("ask88", row["mins_left"])
    return safe_signal(
        row["p_up"],
        row["yes_ask"],
        row["no_ask"],
        row["spot"],
        row["strike"],
        row["mins_left"],
        EDGE_MARGIN,
        min_chance=trade["chance"],
        max_mins=trade["max_mins"],
        max_ask=trade["max_ask"],
        require_edge=trade["require_edge"],
    )[0]


def _settle_pnl(side, ask, result):
    fee = taker_fee(ask)
    if fee is None or side not in ("UP", "DOWN"):
        return None
    won = (side == "UP" and result == "yes") or (side == "DOWN" and result == "no")
    payout = 1.0 if won else 0.0
    return payout - ask - fee


def review_windows(conn, since=None):
    """Settled windows, oldest first, with every buy-window snapshot."""
    since = 0 if since is None else float(since)
    rows = conn.execute(
        """
        SELECT s.ticker, s.ts, s.p_up, s.yes_ask, s.no_ask, s.yes_bid, s.no_bid,
               s.spot, s.strike, s.chart_side, s.pattern, s.mins_left, r.result,
               r.settled_ts
        FROM snapshots s
        JOIN results r ON r.ticker = s.ticker
        WHERE r.result IN ('yes', 'no')
          AND s.ts >= ?
          AND s.p_up IS NOT NULL
          AND s.yes_ask IS NOT NULL
          AND s.no_ask IS NOT NULL
          AND s.mins_left BETWEEN ? AND ?
        ORDER BY COALESCE(r.settled_ts, 0), s.ticker, s.ts, s.id
        """,
        (since, MIN_MINUTES_LEFT, MAX_MINUTES_LEFT),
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


def _first_trade(snapshots, picker):
    for row in snapshots:
        side = picker(row)
        if side not in ("UP", "DOWN"):
            continue
        ask = row["yes_ask"] if side == "UP" else row["no_ask"]
        pnl = _settle_pnl(side, ask, row["result"])
        if pnl is None:
            continue
        return pnl
    return None


def _score_rule(windows, picker):
    trades = []
    for snapshots in windows:
        pnl = _first_trade(snapshots, picker)
        if pnl is not None:
            trades.append(pnl)
    wins = sum(1 for pnl in trades if pnl > 0)
    return {
        "trades": len(trades),
        "wins": wins,
        "win_rate": (wins / len(trades)) if trades else None,
        "pnl": sum(trades) if trades else 0.0,
    }


def _mark(v2, v3):
    if v3["pnl"] > v2["pnl"] + 1e-9:
        return "helped"
    if v3["pnl"] < v2["pnl"] - 1e-9:
        return "hindered"
    return "matched"


def review_rules(conn, since=None):
    windows = review_windows(conn, since)
    later = windows[-LATER_WINDOWS:] if windows else []
    v2 = _score_rule(windows, _v2_signal)
    v3 = _score_rule(windows, _v3_signal)
    safe = _score_rule(windows, _safe_pick)
    later_v2 = _score_rule(later, _v2_signal)
    later_v3 = _score_rule(later, _v3_signal)
    later_safe = _score_rule(later, _safe_pick)
    if not windows:
        verdict = "not enough settled windows yet"
    elif len(later) < LATER_WINDOWS or later_safe["trades"] < MIN_LATER_TRADES:
        verdict = "still collecting later windows before calling the high-accuracy buy a help or a hinder"
    elif later_safe["win_rate"] is not None and later_safe["win_rate"] >= 0.85 and later_safe["pnl"] > 0:
        verdict = "the high-accuracy buy won most later windows and made money after fees"
    elif later_safe["pnl"] > later_v3["pnl"] + 1e-9:
        verdict = "the high-accuracy buy beat the cheap-side price test on the later windows"
    else:
        verdict = "the high-accuracy buy has not proven a later-window edge yet"
    return {
        "windows": len(windows),
        "v2": v2,
        "v3": v3,
        "safe": safe,
        "later_windows": len(later),
        "later_v2": later_v2,
        "later_v3": later_v3,
        "later_safe": later_safe,
        "verdict": verdict,
    }


def print_review(report):
    print(f"{report['windows']} settled windows, first buy in each window")
    for name in ("v2", "v3", "safe"):
        item = report[name]
        rate = "n/a" if item["win_rate"] is None else f"{item['win_rate']:.0%}"
        print(
            f"  {name}: {item['trades']} buys, win rate {rate}, "
            f"held-to-settlement P&L ${item['pnl']:.2f}"
        )
    print(f"later {report['later_windows']} windows:")
    for name, key in (("v2", "later_v2"), ("v3", "later_v3"), ("safe", "later_safe")):
        item = report[key]
        rate = "n/a" if item["win_rate"] is None else f"{item['win_rate']:.0%}"
        print(
            f"  {name}: {item['trades']} buys, win rate {rate}, "
            f"held-to-settlement P&L ${item['pnl']:.2f}"
        )
    print(report["verdict"])
