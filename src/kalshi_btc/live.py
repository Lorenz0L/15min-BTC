"""Read the current paper-trading view from the local database."""

from datetime import datetime, timezone

from kalshi_btc.collector import open_paper_trade
from kalshi_btc.settings import load_exit_settings, load_status


def _level(price, pct, direction):
    if price is None or pct is None:
        return None
    if direction == "stop":
        return price * (1 - pct / 100)
    return price * (1 + pct / 100)


def latest_live(conn):
    """Return the latest window view, hiding later predictions while a trade is open."""
    snapshot = conn.execute(
        "SELECT * FROM snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()
    status, detail = load_status(conn)
    stop_pct, take_pct = load_exit_settings(conn)
    closed = conn.execute(
        """
        SELECT ticker, side, price, exit_price, exit_reason, pnl, exit_ts, ts
        FROM paper_trades
        WHERE pnl IS NOT NULL
        ORDER BY COALESCE(exit_ts, ts) DESC
        LIMIT 1
        """
    ).fetchone()
    totals = conn.execute(
        """
        SELECT COUNT(*) AS closed,
               COALESCE(SUM(pnl), 0) AS pnl,
               COALESCE(SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END), 0) AS wins
        FROM paper_trades
        WHERE pnl IS NOT NULL
        """
    ).fetchone()

    view = {
        "status": status,
        "detail": detail,
        "stop_pct": stop_pct,
        "take_pct": take_pct,
        "closed_trades": totals["closed"],
        "paper_pnl": totals["pnl"],
        "wins": totals["wins"],
        "last_closed": None if closed is None else dict(closed),
        "snapshot": None,
        "holding": None,
        "age_seconds": None,
    }
    if snapshot is None:
        return view

    snapshot = dict(snapshot)
    view["snapshot"] = snapshot
    view["age_seconds"] = max(0.0, datetime.now(timezone.utc).timestamp() - snapshot["ts"])
    trade = open_paper_trade(conn, snapshot["ticker"])
    if trade is None:
        return view

    trade = dict(trade)
    bid = snapshot["yes_bid"] if trade["side"] == "UP" else snapshot["no_bid"]
    view["holding"] = {
        "side": trade["side"],
        "price": trade["price"],
        "bid": bid,
        "stop_price": _level(trade["price"], stop_pct, "stop"),
        "take_price": _level(trade["price"], take_pct, "take"),
    }
    return view
