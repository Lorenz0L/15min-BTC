"""Separate paper buys used only to collect training data.

The main desk keeps the high-win-rate rule. When that rule skips, these
nearby rules can still paper-buy in their own book. Those results stay off
today's main P&L.
"""

from datetime import datetime, timezone

from kalshi_btc.config import PAPER_BUY_IN
from kalshi_btc.fees import taker_fee
from kalshi_btc.gates import safe_signal
from kalshi_btc.scalp import contracts_for_budget
from kalshi_btc.shadow import ENTRY_RULES, buy_limits, load_entry_rule, rule_label

# Rules that can buy more often than the live high-win-rate rule.
# Their scan scores can move the live rule when the current evaluation
# shows a higher win rate, or the same win rate with more profit.
EXPLORE_RULES = (
    "early90",
    "late88",
    "late80",
    "safe88",
    "safe85",
    "safe80",
    "mid90",
    "ask88",
    "trend80",
    "chart_trend80",
)


def maybe_explore_buys(conn, ticker, snap, quotes, gates):
    """Paper-buy explore rules when the main desk did not buy this window."""
    if conn.execute(
        "SELECT ticker FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone():
        return []
    if not gates.get("fresh") or not gates.get("spread") or not gates.get("window"):
        return []
    if not gates.get("daily_loss"):
        return []
    live_rule = load_entry_rule(conn).get("rule")
    opened = []
    for rule in EXPLORE_RULES:
        if rule == live_rule or rule not in ENTRY_RULES:
            continue
        if conn.execute(
            "SELECT ticker FROM explore_trades WHERE ticker = ? AND rule = ?",
            (ticker, rule),
        ).fetchone():
            continue
        trade = buy_limits(
            rule,
            snap.get("mins_left"),
            snap.get("p_up"),
            quotes.get("yes_ask"),
            quotes.get("no_ask"),
            snap.get("spot"),
            snap.get("strike"),
            snap.get("chart_side"),
            snap.get("trend"),
        )
        side, _edge = safe_signal(
            snap.get("p_up"),
            quotes.get("yes_ask"),
            quotes.get("no_ask"),
            snap.get("spot"),
            snap.get("strike"),
            snap.get("mins_left"),
            margin=trade["margin"],
            min_chance=trade["chance"],
            max_mins=trade["max_mins"],
            max_ask=trade["max_ask"],
            require_edge=trade["require_edge"],
            min_ask=trade["min_ask"],
        )
        if side not in ("UP", "DOWN"):
            continue
        ask = quotes.get("yes_ask") if side == "UP" else quotes.get("no_ask")
        size = quotes.get("yes_ask_size") if side == "UP" else quotes.get("no_ask_size")
        count = contracts_for_budget(ask, PAPER_BUY_IN)
        if count < 1:
            continue
        if size is not None and size + 1e-12 < count:
            continue
        fee = taker_fee(ask, count)
        if fee is None:
            continue
        p_up = snap.get("p_up")
        p_side = p_up if side == "UP" else (None if p_up is None else 1.0 - p_up)
        conn.execute(
            """
            INSERT INTO explore_trades(
                ticker, rule, ts, side, price, fee, contracts, budget, p_side
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticker,
                rule,
                datetime.now(timezone.utc).timestamp(),
                side,
                ask,
                fee,
                count,
                PAPER_BUY_IN,
                p_side,
            ),
        )
        opened.append(
            {
                "rule": rule,
                "label": rule_label(rule),
                "side": side,
                "price": ask,
                "count": count,
                "fee": fee,
            }
        )
    return opened


def settle_explore(conn, ticker, result):
    """Score open explore buys at settlement. These holds do not sell early."""
    rows = conn.execute(
        """
        SELECT rule, side, price, fee, contracts
        FROM explore_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchall()
    closed = []
    for trade in rows:
        won = (trade["side"] == "UP" and result == "yes") or (
            trade["side"] == "DOWN" and result == "no"
        )
        payout = 1.0 if won else 0.0
        count = int(trade["contracts"] or 1)
        pnl = count * payout - count * trade["price"] - trade["fee"]
        conn.execute(
            """
            UPDATE explore_trades
            SET result = ?, pnl = ?
            WHERE ticker = ? AND rule = ?
            """,
            (result, pnl, ticker, trade["rule"]),
        )
        closed.append({"rule": trade["rule"], "pnl": pnl, "side": trade["side"]})
    return closed


def explore_summary(conn):
    """Win rate and dollars for each explore rule."""
    rows = conn.execute(
        """
        SELECT rule,
               COUNT(*) AS trades,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
               COALESCE(SUM(pnl), 0) AS pnl,
               SUM(CASE WHEN pnl IS NULL THEN 1 ELSE 0 END) AS open_n
        FROM explore_trades
        GROUP BY rule
        """
    ).fetchall()
    scored = []
    for row in rows:
        closed = int(row["trades"] or 0) - int(row["open_n"] or 0)
        wins = int(row["wins"] or 0)
        scored.append(
            {
                "rule": row["rule"],
                "label": rule_label(row["rule"]),
                "trades": closed,
                "open": int(row["open_n"] or 0),
                "wins": wins,
                "win_rate": (wins / closed) if closed else None,
                "pnl": float(row["pnl"] or 0),
            }
        )
    scored.sort(
        key=lambda item: (
            item["win_rate"] or 0,
            item["pnl"],
            item["trades"],
        ),
        reverse=True,
    )
    open_n = conn.execute(
        "SELECT COUNT(*) AS n FROM explore_trades WHERE pnl IS NULL"
    ).fetchone()["n"]
    closed_n = conn.execute(
        "SELECT COUNT(*) AS n FROM explore_trades WHERE pnl IS NOT NULL"
    ).fetchone()["n"]
    return {"rules": scored, "open": open_n, "closed": closed_n}
