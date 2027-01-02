"""Store what a stop would have done, without selling the paper trade.

The paper desk still holds to settlement. These notes only record whether a
theoretical stop would have saved money or sold a trade that later bounced back.
"""

from datetime import datetime, timezone

from kalshi_btc.exits import stop_price
from kalshi_btc.fees import taker_fee
from kalshi_btc.stake import trade_count

STOP_PCTS = (10.0, 20.0, 30.0, 40.0, 50.0)


def record_hold_quote(conn, ticker, side, yes_bid, no_bid, mins_left=None, ts=None):
    """Save one sell price while a paper trade is open."""
    bid = yes_bid if side == "UP" else no_bid
    if bid is None or not 0 < bid < 1:
        return None
    stamp = datetime.now(timezone.utc).timestamp() if ts is None else float(ts)
    conn.execute(
        """
        INSERT INTO hold_quotes(ticker, ts, mins_left, bid)
        VALUES (?, ?, ?, ?)
        """,
        (ticker, stamp, mins_left, bid),
    )
    return bid


def _hold_path(conn, ticker):
    return conn.execute(
        """
        SELECT ts, mins_left, bid
        FROM hold_quotes
        WHERE ticker = ? AND bid > 0 AND bid < 1
        ORDER BY ts, id
        """,
        (ticker,),
    ).fetchall()


def _stop_pnl(trade, bid):
    count = trade_count(trade)
    exit_fee = taker_fee(bid, count)
    if exit_fee is None:
        return None
    return count * bid - count * trade["price"] - trade["fee"] - exit_fee


def score_stop_notes(conn, ticker):
    """Score each theoretical stop against the settled hold-to-close result."""
    trade = conn.execute(
        """
        SELECT ticker, side, price, fee, contracts, pnl, result
        FROM paper_trades
        WHERE ticker = ? AND pnl IS NOT NULL
        """,
        (ticker,),
    ).fetchone()
    if trade is None:
        return []
    path = _hold_path(conn, ticker)
    low_bid = min((row["bid"] for row in path), default=None)
    notes = []
    for pct in STOP_PCTS:
        level = stop_price(trade["price"], pct)
        hit = None
        if len(path) >= 2:
            for row in path:
                if row["bid"] <= level + 1e-12:
                    hit = row
                    break
        if len(path) < 2:
            outcome = "no path"
            stop_pnl = None
            saved = None
            hit_flag = None
            hit_ts = None
            hit_bid = None
        elif hit is None:
            outcome = "held"
            stop_pnl = trade["pnl"]
            saved = 0.0
            hit_flag = 0
            hit_ts = None
            hit_bid = None
        else:
            stop_pnl = _stop_pnl(trade, hit["bid"])
            saved = None if stop_pnl is None else stop_pnl - trade["pnl"]
            hit_flag = 1
            hit_ts = hit["ts"]
            hit_bid = hit["bid"]
            if saved is None:
                outcome = "held"
            elif saved > 1e-9:
                outcome = "saved"
            elif saved < -1e-9:
                outcome = "bounced"
            else:
                outcome = "same"
        conn.execute(
            """
            INSERT OR REPLACE INTO stop_notes(
                ticker, stop_pct, stop_price, path_quotes, low_bid, hit, hit_ts, hit_bid,
                stop_pnl, hold_pnl, outcome, saved
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticker,
                pct,
                level,
                len(path),
                low_bid,
                hit_flag,
                hit_ts,
                hit_bid,
                stop_pnl,
                trade["pnl"],
                outcome,
                saved,
            ),
        )
        notes.append(
            {
                "ticker": ticker,
                "stop_pct": pct,
                "outcome": outcome,
                "saved": saved,
                "stop_pnl": stop_pnl,
                "hold_pnl": trade["pnl"],
            }
        )
    conn.commit()
    return notes


def review_stop_notes(conn):
    """Fill stop notes for every closed paper trade."""
    rows = conn.execute(
        "SELECT ticker FROM paper_trades WHERE pnl IS NOT NULL ORDER BY ts, ticker"
    ).fetchall()
    scored = 0
    for row in rows:
        existing = conn.execute(
            """
            SELECT outcome, path_quotes FROM stop_notes
            WHERE ticker = ? AND stop_pct = ?
            """,
            (row["ticker"], STOP_PCTS[0]),
        ).fetchone()
        path_n = conn.execute(
            "SELECT COUNT(*) AS n FROM hold_quotes WHERE ticker = ?",
            (row["ticker"],),
        ).fetchone()["n"]
        if existing is not None and not (
            existing["outcome"] == "no path" and path_n >= 2
        ):
            continue
        score_stop_notes(conn, row["ticker"])
        scored += 1
    return scored


def stop_note_summary(conn, since=None):
    """Summarize theoretical stops. Paper results stay the hold-to-settlement P&L."""
    review_stop_notes(conn)
    params = []
    where = "WHERE p.pnl IS NOT NULL"
    if since is not None:
        where += " AND p.ts >= ?"
        params.append(since)
    missing = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM paper_trades p
        {where}
          AND NOT EXISTS (
            SELECT 1 FROM hold_quotes h WHERE h.ticker = p.ticker
          )
        """,
        params,
    ).fetchone()["n"]
    levels = []
    for pct in STOP_PCTS:
        rows = conn.execute(
            f"""
            SELECT n.outcome, n.saved, n.stop_pnl, n.hold_pnl
            FROM stop_notes n
            JOIN paper_trades p ON p.ticker = n.ticker
            {where} AND n.stop_pct = ? AND n.outcome != 'no path'
            """,
            [*params, pct],
        ).fetchall()
        if not rows:
            levels.append(
                {
                    "stop_pct": pct,
                    "trades": 0,
                    "saved": 0,
                    "bounced": 0,
                    "held": 0,
                    "hold_pnl": 0.0,
                    "stop_pnl": 0.0,
                    "net": 0.0,
                }
            )
            continue
        levels.append(
            {
                "stop_pct": pct,
                "trades": len(rows),
                "saved": sum(1 for row in rows if row["outcome"] == "saved"),
                "bounced": sum(1 for row in rows if row["outcome"] == "bounced"),
                "held": sum(1 for row in rows if row["outcome"] == "held"),
                "hold_pnl": sum(row["hold_pnl"] for row in rows),
                "stop_pnl": sum(row["stop_pnl"] or 0 for row in rows),
                "net": sum(row["saved"] or 0 for row in rows),
            }
        )
    scored = max((level["trades"] for level in levels), default=0)
    return {
        "scored": scored,
        "missing_path": missing,
        "levels": levels,
        "ready": scored >= 8,
    }
