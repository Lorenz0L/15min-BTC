"""Dollar buy-in for the paper desk.

The desk puts $5 into a buy. After 2 closed losses in a row, the next
buys use $3 until a closed trade wins.
"""

from kalshi_btc import config
from kalshi_btc.db import load_epoch
from kalshi_btc.fees import taker_fee
from kalshi_btc.scalp import contracts_for_budget


def lose_streak(conn):
    """Count the current run of closed paper losses since the evaluation epoch."""
    epoch = load_epoch(conn) or 0
    rows = conn.execute(
        """
        SELECT pnl FROM paper_trades
        WHERE pnl IS NOT NULL AND ts >= ?
        ORDER BY COALESCE(exit_ts, ts) DESC, ts DESC
        """,
        (epoch,),
    ).fetchall()
    losses = 0
    for row in rows:
        if row["pnl"] < 0:
            losses += 1
        else:
            break
    return losses


def paper_budget(conn):
    """Return the dollar buy-in for the next paper trade."""
    if lose_streak(conn) >= config.PAPER_STREAK_LOSSES:
        return config.PAPER_STREAK_BUY_IN
    return config.PAPER_BUY_IN


def paper_size(conn, price):
    """Return the buy-in, contract count, fee, and dollars paid for this ask."""
    budget = paper_budget(conn)
    count = contracts_for_budget(price, budget)
    if count < 1:
        return None
    fee = taker_fee(price, count)
    if fee is None:
        return None
    return {
        "budget": budget,
        "count": count,
        "fee": fee,
        "paid": count * price + fee,
        "streak": lose_streak(conn),
    }


def trade_count(trade):
    """Old 1-contract rows have no saved count."""
    if trade is None:
        return 1
    try:
        count = trade["contracts"]
    except (KeyError, IndexError, TypeError):
        count = None
    if count is None:
        return 1
    return max(1, int(count))
