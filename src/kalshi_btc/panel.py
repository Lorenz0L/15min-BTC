"""Numbers for the local panel: today's goal stats, buy checks, and scores."""

import json

from kalshi_btc import config
from kalshi_btc.db import load_epoch, load_score_epoch
from kalshi_btc.explore import explore_summary
from kalshi_btc.gates import favored_side, today_start
from kalshi_btc.learn import load_time_rule, review_time, review_votes, time_margin, voter_record
from kalshi_btc.review import review_rules
from kalshi_btc.score import window_rows
from kalshi_btc.shadow import load_entry_rule, rule_label, score_shadow_since, settled_key
from kalshi_btc.stoplog import stop_note_summary


def today_stats(conn):
    """Win rate, share of windows traded, streak, and daily stop use for today."""
    start = today_start(conn)
    closed = conn.execute(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(pnl > 0), 0) AS wins, COALESCE(SUM(pnl), 0) AS pnl
        FROM paper_trades
        WHERE pnl IS NOT NULL AND COALESCE(exit_ts, ts) >= ?
        """,
        (start,),
    ).fetchone()
    windows = conn.execute(
        """
        SELECT COUNT(DISTINCT s.ticker) AS seen, COUNT(DISTINCT p.ticker) AS traded
        FROM snapshots s LEFT JOIN paper_trades p ON p.ticker = s.ticker
        WHERE s.ts >= ? AND s.mins_left BETWEEN ? AND ?
        """,
        (start, config.MIN_MINUTES_LEFT, config.MAX_MINUTES_LEFT),
    ).fetchone()
    streak = 0
    for row in conn.execute(
        """
        SELECT pnl FROM paper_trades WHERE pnl IS NOT NULL AND ts >= ?
        ORDER BY COALESCE(exit_ts, ts) DESC, ts DESC
        """,
        (load_epoch(conn) or 0,),
    ):
        step = 1 if row["pnl"] > 0 else -1
        if streak * step < 0:
            break
        streak += step
    return {
        "closed": closed["n"],
        "wins": closed["wins"],
        "win_rate": closed["wins"] / closed["n"] if closed["n"] else None,
        "pnl": closed["pnl"],
        "windows": windows["seen"],
        "traded": windows["traded"],
        "traded_share": windows["traded"] / windows["seen"] if windows["seen"] else None,
        "streak": streak,
        "stop_used": max(0.0, -closed["pnl"]),
        "stop_limit": config.PAPER_DAILY_LOSS,
    }


def buy_checks(conn, view):
    """List each thing the main buy needs on the latest scan, as (name, passed, detail)."""
    snapshot = view.get("snapshot")
    entry = view.get("entry_rule")
    if not snapshot or not entry or view.get("holding") or view.get("locked"):
        return []
    mins = snapshot.get("mins_left")
    pick = favored_side(
        snapshot.get("p_up"),
        snapshot.get("yes_ask"),
        snapshot.get("no_ask"),
        snapshot.get("spot"),
        snapshot.get("strike"),
    )
    if pick is None or mins is None:
        return [("Live data", False, "missing")]
    side = "Up" if pick["side"] == "UP" else "Down"
    ask = pick["ask"] if pick["ask"] is not None and 0 < pick["ask"] < 1 else None
    latest = min(entry["max_mins"], config.MAX_MINUTES_LEFT)
    low = entry.get("min_ask")
    high = min(entry.get("max_ask") or config.MAX_BUY_ASK, config.MAX_BUY_ASK)
    wanted = f"{high:.2f} or less" if low is None else f"{low:.2f} to {high:.2f}"
    checks = [
        (
            "Time left",
            config.MIN_MINUTES_LEFT <= mins <= latest,
            f"{mins:.1f}m, needs {config.MIN_MINUTES_LEFT:g} to {latest:g}",
        ),
        (
            f"Model favors {side}",
            pick["chance"] + 1e-12 >= entry["chance"],
            f"{pick['chance']:.0%}, needs {entry['chance']:.0%}",
        ),
        (
            "BTC on that side",
            bool(pick["on_side"]),
            "yes" if pick["on_side"] else "no",
        ),
        (
            f"{side} price",
            ask is not None and ask <= high + 1e-12 and (low is None or ask + 1e-12 >= low),
            f"{'n/a' if ask is None else f'{ask:.2f}'}, needs {wanted}",
        ),
    ]
    if entry.get("require_edge", True):
        margin = entry.get("margin")
        if margin is None:
            margin = time_margin(mins, load_time_rule(conn).get("rule", "flat"))
        edge = pick["edge"]
        checks.append(
            (
                "Edge after fee",
                edge is not None and edge + 1e-12 >= margin,
                f"{'n/a' if edge is None else f'{edge:+.2f}'}, needs {margin:+.2f}",
            )
        )
    # The scanner already judged these on the same window.
    row = conn.execute(
        "SELECT gates FROM decision_log WHERE ticker = ? ORDER BY id DESC LIMIT 1",
        (snapshot["ticker"],),
    ).fetchone()
    gates = json.loads(row["gates"]) if row is not None and row["gates"] else {}
    if "spread" in gates:
        checks.append(("Bid and ask are close", gates["spread"], "yes" if gates["spread"] else "no"))
    for name, label, detail in (
        ("daily_loss", "Daily stop", "reached"),
        ("size", "Contracts for sale", "not enough"),
        ("votes", "Vote rule", "blocked"),
    ):
        if gates.get(name) is False:
            checks.append((label, False, detail))
    return checks


_REPORT = {"key": None, "value": None}


def score_report(conn):
    """Score tab data. These scans are slow and only change when a window settles."""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    epoch = load_score_epoch(conn)
    key = (path, epoch, settled_key(conn), load_entry_rule(conn).get("rule"))
    if _REPORT["key"] != key:
        since = None
        if epoch is not None:
            paper = conn.execute(
                """
                SELECT COUNT(*) AS closed,
                       COALESCE(SUM(pnl), 0) AS pnl,
                       COALESCE(SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END), 0) AS wins
                FROM paper_trades
                WHERE pnl IS NOT NULL AND ts >= ?
                """,
                (epoch,),
            ).fetchone()
            since = {
                "windows": window_rows(conn, epoch),
                "review": review_rules(conn, epoch),
                "shadow": score_shadow_since(conn, epoch),
                "paper": dict(paper),
            }
        _REPORT["value"] = {
            "windows": window_rows(conn),
            "review": review_rules(conn),
            "votes": review_votes(conn),
            "time_rule": review_time(conn),
            "shadow": score_shadow_since(conn, 0),
            "stops": stop_note_summary(conn),
            "voters": voter_record(conn),
            "v3": since,
        }
        _REPORT["key"] = key
    live = load_entry_rule(conn)
    report = dict(_REPORT["value"])
    report["shadow"] = dict(
        report["shadow"],
        rule=live.get("rule"),
        label=rule_label(live.get("rule")),
        reason=live.get("reason", ""),
    )
    report["explore"] = explore_summary(conn)
    return report
