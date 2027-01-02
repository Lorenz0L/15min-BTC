"""Vote on a priced signal, then review closed paper trades.

Safety gates still cannot be outvoted. A vote rule goes live only after
later closed trades are profitable. Among those rules, the highest win
rate goes live, and profit breaks a tie.
"""

import json
import sqlite3
from datetime import datetime, timezone

from kalshi_btc import config
from kalshi_btc.gates import priced_signal

VOTERS = ("model", "chart", "pattern", "candle", "trend")
RULES = ("price", "agree2", "chart", "candle", "trend")
TIME_RULES = ("flat", "early8")
LATER_TRADES = 16
MIN_LATER_TRADES = 8


def collect_votes(p_up, chart_side, pattern, candle_pattern, trend):
    model = "FLAT"
    if p_up is not None:
        model = "UP" if p_up >= 0.5 else "DOWN"
    return {
        "model": model,
        "chart": chart_side or "FLAT",
        "pattern": pattern or "FLAT",
        "candle": candle_pattern or "FLAT",
        "trend": trend or "FLAT",
    }


def vote_tally(side, votes):
    agree = []
    disagree = []
    for name in VOTERS:
        value = (votes or {}).get(name) or "FLAT"
        if value == side:
            agree.append(name)
        elif value in ("UP", "DOWN"):
            disagree.append(name)
    return {"agree": agree, "disagree": disagree, "agree_count": len(agree)}


def vote_allows(side, votes, rule):
    if side not in ("UP", "DOWN") or rule in (None, "price"):
        return True
    tally = vote_tally(side, votes)
    if rule == "agree2":
        return tally["agree_count"] >= 2
    if rule in ("chart", "candle", "trend"):
        return (votes or {}).get(rule) == side
    return True


def time_margin(mins_left, rule):
    if rule == "early8" and mins_left is not None and mins_left > config.EARLY_MINUTES_LEFT:
        return config.EARLY_EDGE_MARGIN
    return config.EDGE_MARGIN


def load_time_rule(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'time_rule'"
    ).fetchone()
    if row is None:
        return {
            "rule": "flat",
            "reason": "using the same 5% edge all window until later trades test a stricter early edge",
        }
    return json.loads(row["value"])


def save_time_rule(conn, payload):
    from kalshi_btc.changelog import log_rule_if_changed

    previous = load_time_rule(conn)
    log_rule_if_changed(
        conn,
        "time rule",
        previous.get("rule", "flat"),
        payload.get("rule", "flat"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('time_rule', ?)",
        (json.dumps(payload),),
    )
    conn.commit()


def load_rule(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'vote_rule'"
    ).fetchone()
    if row is None:
        return {"rule": "price", "reason": "using the price test until later trades test a vote rule"}
    return json.loads(row["value"])


def save_rule(conn, payload):
    from kalshi_btc.changelog import log_rule_if_changed

    previous = load_rule(conn)
    log_rule_if_changed(
        conn,
        "vote rule",
        previous.get("rule", "price"),
        payload.get("rule", "price"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('vote_rule', ?)",
        (json.dumps(payload),),
    )
    conn.commit()


def _votes_from_snapshot(row):
    return collect_votes(
        row["p_up"],
        row["chart_side"] if "chart_side" in row.keys() else None,
        row["pattern"] if "pattern" in row.keys() else None,
        row["candle_pattern"] if "candle_pattern" in row.keys() else None,
        row["trend"] if "trend" in row.keys() else None,
    )


def _nearest_snapshot(conn, ticker, ts):
    return conn.execute(
        """
        SELECT p_up, chart_side, pattern, candle_pattern, trend, yes_ask, no_ask,
               spot, strike, mins_left, body, upper_wick, lower_wick
        FROM snapshots
        WHERE ticker = ? AND ts <= ?
        ORDER BY ts DESC, id DESC
        LIMIT 1
        """,
        (ticker, ts),
    ).fetchone()


def _history_note(conn, votes):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'model_state'"
    ).fetchone()
    if row is None:
        return None
    study = json.loads(row["value"]).get("candle_study") or []
    notes = []
    mapping = (("candle", "candle_pattern"), ("trend", "trend"))
    for vote_name, study_name in mapping:
        side = (votes or {}).get(vote_name)
        if side not in ("UP", "DOWN"):
            continue
        match = next(
            (
                item
                for item in study
                if item.get("name") == study_name and item.get("side") == side
            ),
            None,
        )
        if match:
            notes.append(
                f"later history {study_name} {side} settled up {match['up_rate']:.0%} "
                f"of {match['windows']} windows"
            )
    return "; ".join(notes) if notes else None


def _why(trade, votes, result, snap=None, history=None):
    tally = vote_tally(trade["side"], votes)
    bits = [
        f"{trade['side']} at {trade['price']:.2f}",
        f"exit {trade['exit_reason'] or 'open'}",
        f"P&L ${trade['pnl']:.2f}",
    ]
    if snap is not None:
        if snap["p_up"] is not None:
            chance = snap["p_up"] if trade["side"] == "UP" else 1.0 - snap["p_up"]
            bits.append(f"model chance {chance:.0%}")
        if snap["spot"] is not None and snap["strike"] is not None:
            side_of_target = "above" if snap["spot"] >= snap["strike"] else "below"
            bits.append(f"BTC {side_of_target} the target")
        if snap["mins_left"] is not None:
            bits.append(f"{snap['mins_left']:.1f} minutes left")
        bits.append(
            "candles "
            f"chart {snap['chart_side'] or 'FLAT'}, "
            f"pattern {snap['pattern'] or 'FLAT'}, "
            f"candle {snap['candle_pattern'] or 'FLAT'}, "
            f"trend {snap['trend'] or 'FLAT'}"
        )
        if snap["body"] is not None:
            bits.append(
                f"candle body {snap['body']:.2f}, "
                f"upper wick {snap['upper_wick']:.2f}, "
                f"lower wick {snap['lower_wick']:.2f}"
            )
    if history:
        bits.append(history)
    if result in ("yes", "no"):
        settled = "Up" if result == "yes" else "Down"
        bits.append(f"window settled {settled}")
        bought_won = (trade["side"] == "UP" and result == "yes") or (
            trade["side"] == "DOWN" and result == "no"
        )
        bits.append("the bought side settled correctly" if bought_won else "the bought side settled wrong")
    if tally["agree"]:
        bits.append("agreed: " + ", ".join(tally["agree"]))
    if tally["disagree"]:
        bits.append("disagreed: " + ", ".join(tally["disagree"]))
    if trade["pnl"] > 0:
        bits.append("this trade made money")
    else:
        bits.append("this trade lost money")
    return "; ".join(bits)


def review_closed(conn):
    """Write a reason for every closed paper trade that does not have one yet."""
    rows = conn.execute(
        """
        SELECT ticker, ts, side, price, pnl, exit_reason, result, votes
        FROM paper_trades
        WHERE pnl IS NOT NULL
        ORDER BY COALESCE(exit_ts, ts), ticker
        """
    ).fetchall()
    added = 0
    for trade in rows:
        exists = conn.execute(
            "SELECT ticker, why FROM trade_reviews WHERE ticker = ?", (trade["ticker"],)
        ).fetchone()
        votes = json.loads(trade["votes"]) if trade["votes"] else None
        snap = _nearest_snapshot(conn, trade["ticker"], trade["ts"])
        if votes is None:
            votes = _votes_from_snapshot(snap) if snap else collect_votes(None, None, None, None, None)
        result = trade["result"]
        if result not in ("yes", "no"):
            settled = conn.execute(
                "SELECT result FROM results WHERE ticker = ?", (trade["ticker"],)
            ).fetchone()
            result = settled["result"] if settled else None
        won = None
        if result in ("yes", "no"):
            won = int(
                (trade["side"] == "UP" and result == "yes")
                or (trade["side"] == "DOWN" and result == "no")
            )
        why = _why(trade, votes, result, snap, _history_note(conn, votes))
        mins_left = None if snap is None else snap["mins_left"]
        if exists:
            if exists["why"] != why:
                conn.execute(
                    """
                    UPDATE trade_reviews
                    SET result = ?, won = ?, votes = ?, why = ?, mins_left = ?
                    WHERE ticker = ?
                    """,
                    (result, won, json.dumps(votes), why, mins_left, trade["ticker"]),
                )
                added += 1
            continue
        try:
            conn.execute(
                """
                INSERT INTO trade_reviews(ticker, ts, side, pnl, exit_reason, result, won, votes, why, mins_left)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade["ticker"],
                    datetime.now(timezone.utc).timestamp(),
                    trade["side"],
                    trade["pnl"],
                    trade["exit_reason"],
                    result,
                    won,
                    json.dumps(votes),
                    why,
                    mins_left,
                ),
            )
        except sqlite3.IntegrityError:
            # The panel and the scanner can both review the same newly closed trade.
            continue
        added += 1
    if added:
        conn.commit()
    return added


def _score_rule(reviews, rule):
    kept = []
    for row in reviews:
        votes = json.loads(row["votes"])
        if vote_allows(row["side"], votes, rule):
            kept.append(row)
    wins = sum(1 for row in kept if row["pnl"] > 0)
    return {
        "trades": len(kept),
        "wins": wins,
        "win_rate": (wins / len(kept)) if kept else None,
        "pnl": sum(row["pnl"] for row in kept) if kept else 0.0,
    }


def review_votes(conn):
    review_closed(conn)
    from kalshi_btc.db import load_epoch

    epoch = load_epoch(conn)
    if epoch is None:
        reviews = conn.execute(
            "SELECT * FROM trade_reviews ORDER BY ts, ticker"
        ).fetchall()
    else:
        reviews = conn.execute(
            """
            SELECT r.* FROM trade_reviews r
            JOIN paper_trades p ON p.ticker = r.ticker
            WHERE p.ts >= ?
            ORDER BY r.ts, r.ticker
            """,
            (epoch,),
        ).fetchall()
    later = reviews[-LATER_TRADES:] if reviews else []
    scores = {rule: _score_rule(reviews, rule) for rule in RULES}
    later_scores = {rule: _score_rule(later, rule) for rule in RULES}
    current = load_rule(conn).get("rule", "price")
    chosen = current
    reason = "still collecting later closed trades before changing the vote rule"
    if len(later) >= MIN_LATER_TRADES:
        eligible = [
            rule
            for rule in RULES
            if later_scores[rule]["trades"] >= MIN_LATER_TRADES and later_scores[rule]["pnl"] > 0
        ]
        if eligible:
            chosen = max(
                eligible,
                key=lambda rule: (
                    later_scores[rule]["win_rate"] or 0,
                    later_scores[rule]["pnl"],
                    later_scores[rule]["trades"],
                ),
            )
            reason = f"{chosen} has the highest later win rate among profitable vote rules"
        else:
            chosen = "price"
            reason = "no vote rule made money on the later closed trades, so the price test stays live"
    payload = {
        "rule": chosen,
        "reason": reason,
        "scores": scores,
        "later_scores": later_scores,
        "later_trades": len(later),
        "reviews": len(reviews),
    }
    if chosen != current or load_rule(conn).get("reason") != reason:
        save_rule(conn, payload)
    else:
        # Keep the latest scores even when the rule stays the same.
        save_rule(conn, payload)
    return payload


def _time_keeps(conn, review, rule):
    if rule == "flat":
        return True
    trade = conn.execute(
        "SELECT ts, side FROM paper_trades WHERE ticker = ?", (review["ticker"],)
    ).fetchone()
    if trade is None:
        return True
    snap = _nearest_snapshot(conn, review["ticker"], trade["ts"])
    if snap is None:
        return True
    side, _edge = priced_signal(
        snap["p_up"],
        snap["yes_ask"],
        snap["no_ask"],
        time_margin(snap["mins_left"], rule),
    )
    return side == trade["side"]


def _score_time_rule(conn, reviews, rule):
    kept = [row for row in reviews if _time_keeps(conn, row, rule)]
    wins = sum(1 for row in kept if row["pnl"] > 0)
    return {
        "trades": len(kept),
        "wins": wins,
        "win_rate": (wins / len(kept)) if kept else None,
        "pnl": sum(row["pnl"] for row in kept) if kept else 0.0,
    }


def review_time(conn):
    review_closed(conn)
    from kalshi_btc.db import load_epoch

    epoch = load_epoch(conn)
    if epoch is None:
        reviews = conn.execute(
            "SELECT * FROM trade_reviews ORDER BY ts, ticker"
        ).fetchall()
    else:
        reviews = conn.execute(
            """
            SELECT r.* FROM trade_reviews r
            JOIN paper_trades p ON p.ticker = r.ticker
            WHERE p.ts >= ?
            ORDER BY r.ts, r.ticker
            """,
            (epoch,),
        ).fetchall()
    later = reviews[-LATER_TRADES:] if reviews else []
    scores = {rule: _score_time_rule(conn, reviews, rule) for rule in TIME_RULES}
    later_scores = {rule: _score_time_rule(conn, later, rule) for rule in TIME_RULES}
    current = load_time_rule(conn).get("rule", "flat")
    chosen = current
    reason = "still collecting later closed trades before changing the early-window edge"
    if len(later) >= MIN_LATER_TRADES:
        eligible = [
            rule
            for rule in TIME_RULES
            if later_scores[rule]["trades"] >= MIN_LATER_TRADES and later_scores[rule]["pnl"] > 0
        ]
        if eligible:
            chosen = max(
                eligible,
                key=lambda rule: (
                    later_scores[rule]["win_rate"] or 0,
                    later_scores[rule]["pnl"],
                    later_scores[rule]["trades"],
                ),
            )
            reason = f"{chosen} has the highest later win rate among profitable time rules"
        else:
            chosen = "flat"
            reason = "no time rule made money on the later closed trades, so the same 5% edge stays live"
    payload = {
        "rule": chosen,
        "reason": reason,
        "scores": scores,
        "later_scores": later_scores,
        "later_trades": len(later),
    }
    save_time_rule(conn, payload)
    return payload


def voter_record(conn):
    review_closed(conn)
    rows = conn.execute("SELECT side, pnl, votes FROM trade_reviews").fetchall()
    record = []
    for name in VOTERS:
        agreed = [row for row in rows if json.loads(row["votes"]).get(name) == row["side"]]
        if not agreed:
            continue
        wins = sum(1 for row in agreed if row["pnl"] > 0)
        record.append(
            {
                "voter": name,
                "trades": len(agreed),
                "win_rate": wins / len(agreed),
                "pnl": sum(row["pnl"] for row in agreed),
            }
        )
    return record
