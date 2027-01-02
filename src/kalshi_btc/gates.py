"""Buy only when the model's chance beats the ask plus the fee.

Safety checks stay separate. A strong edge cannot skip them.
"""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from kalshi_btc import config
from kalshi_btc.fees import taker_fee

PT = ZoneInfo("America/Los_Angeles")


def side_edge(chance, ask):
    """Chance minus the ask minus the estimated fee, or None if unusable."""
    fee = taker_fee(ask)
    if chance is None or ask is None or fee is None or not 0 < ask < 1:
        return None
    return chance - ask - fee


def priced_signal(p_up, yes_ask, no_ask, margin=None):
    """Return UP or DOWN only when that side's edge clears the margin."""
    if p_up is None:
        return "SKIP", None
    margin = config.EDGE_MARGIN if margin is None else margin
    up_edge = side_edge(p_up, yes_ask)
    down_edge = side_edge(1.0 - p_up, no_ask)
    choices = []
    if up_edge is not None and up_edge + 1e-12 >= margin:
        choices.append(("UP", up_edge))
    if down_edge is not None and down_edge + 1e-12 >= margin:
        choices.append(("DOWN", down_edge))
    if not choices:
        edges = [edge for edge in (up_edge, down_edge) if edge is not None]
        return "SKIP", (max(edges) if edges else None)
    side, edge = max(choices, key=lambda item: item[1])
    return side, edge


def favored_side(p_up, yes_ask, no_ask, spot, strike):
    """Return the side the model currently favors, with chance and ask."""
    if p_up is None:
        return None
    if p_up >= 0.5:
        side, chance, ask = "UP", p_up, yes_ask
        on_side = None if spot is None or strike is None else spot >= strike
    else:
        side, chance, ask = "DOWN", 1.0 - p_up, no_ask
        on_side = None if spot is None or strike is None else spot <= strike
    return {
        "side": side,
        "chance": chance,
        "ask": ask,
        "edge": side_edge(chance, ask),
        "on_side": on_side,
    }


def skip_reason(
    p_up,
    yes_ask,
    no_ask,
    spot,
    strike,
    mins_left,
    min_chance=None,
    max_mins=None,
    margin=None,
    max_ask=None,
    require_edge=True,
    min_ask=None,
):
    """Say why the main desk is not buying on this scan."""
    pick = favored_side(p_up, yes_ask, no_ask, spot, strike)
    if pick is None or mins_left is None:
        return "missing chance or time"
    min_chance = config.SAFE_CHANCE if min_chance is None else min_chance
    max_mins = config.SAFE_MAX_MINUTES_LEFT if max_mins is None else max_mins
    margin = config.EDGE_MARGIN if margin is None else margin
    if mins_left > max_mins + 1e-12:
        return "too early in the window"
    if pick["chance"] + 1e-12 < min_chance:
        if (
            min_chance > config.SAFE_CHANCE + 1e-12
            and mins_left > config.SAFE_MAX_MINUTES_LEFT + 1e-12
        ):
            return "chance is not high enough for an early buy"
        return "chance is not high enough"
    if not pick["on_side"]:
        return "BTC is not on that side of the target"
    if pick["ask"] is None or not 0 < pick["ask"] < 1:
        return "ask is missing"
    cap = config.MAX_BUY_ASK if max_ask is None else min(max_ask, config.MAX_BUY_ASK)
    if pick["ask"] > cap + 1e-12:
        return "ask is above the buy cap"
    if min_ask is not None and pick["ask"] + 1e-12 < min_ask:
        return "Kalshi is not sure enough of that side yet"
    if pick["edge"] is None:
        return "ask is missing"
    if require_edge and pick["edge"] + 1e-12 < margin:
        return "ask is too rich to profit after the fee"
    return "ready"


def safe_signal(
    p_up,
    yes_ask,
    no_ask,
    spot,
    strike,
    mins_left,
    margin=None,
    min_chance=None,
    max_mins=None,
    max_ask=None,
    require_edge=True,
    min_ask=None,
):
    """Buy the favored side only when the chance is high and the price still pays.

    The main desk uses this rule. A cheap underdog can clear the price test
    and still be the less likely side, so that path stays off the main buy.
    """
    if p_up is None or spot is None or strike is None or mins_left is None:
        return "SKIP", None
    pick = favored_side(p_up, yes_ask, no_ask, spot, strike)
    reason = skip_reason(
        p_up,
        yes_ask,
        no_ask,
        spot,
        strike,
        mins_left,
        min_chance,
        max_mins,
        margin,
        max_ask,
        require_edge,
        min_ask,
    )
    if reason != "ready":
        return "SKIP", None if pick is None else pick["edge"]
    return pick["side"], pick["edge"]


def today_start(conn):
    """Start of the Pacific day, or the evaluation reset if that came later."""
    from kalshi_btc.db import load_epoch

    start = datetime.now(PT).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    epoch = load_epoch(conn)
    if epoch is not None:
        start = max(start, epoch)
    return start


def _today_paper_pnl(conn):
    row = conn.execute(
        """
        SELECT COALESCE(SUM(pnl), 0) FROM paper_trades
        WHERE pnl IS NOT NULL AND COALESCE(exit_ts, ts) >= ?
        """,
        (today_start(conn),),
    ).fetchone()
    return float(row[0] or 0)


def safety_gates(conn, quotes, spot, strike, p_up, mins):
    """Return each safety check and whether every required check passed."""
    yes_bid, yes_ask = quotes.get("yes_bid"), quotes.get("yes_ask")
    no_bid, no_ask = quotes.get("no_bid"), quotes.get("no_ask")

    def _spread(bid, ask):
        if bid is None or ask is None or not (0 < bid < 1 and 0 < ask < 1):
            return None
        return ask - bid

    spreads = [value for value in (_spread(yes_bid, yes_ask), _spread(no_bid, no_ask)) if value is not None]
    yes_size = quotes.get("yes_ask_size")
    no_size = quotes.get("no_ask_size")
    sizes = [value for value in (yes_size, no_size) if value is not None]
    daily = _today_paper_pnl(conn)
    gates = {
        "fresh": bool(
            spot and strike and p_up is not None and mins is not None
            and yes_ask is not None and no_ask is not None
            and 0 < yes_ask < 1 and 0 < no_ask < 1
        ),
        "spread": (not spreads) or max(spreads) <= config.MAX_SPREAD + 1e-12,
        "size": (not sizes) or min(sizes) >= 1,
        "daily_loss": daily > -config.PAPER_DAILY_LOSS,
        "window": config.MIN_MINUTES_LEFT <= (mins or 0) <= config.MAX_MINUTES_LEFT,
    }
    gates["ok"] = all(gates.values())
    gates["daily_pnl"] = daily
    return gates


def log_decision(conn, ticker, p_up, quotes, signal, edge, gates, bought, votes=None):
    conn.execute(
        """
        INSERT INTO decision_log(ts, ticker, p_up, yes_ask, no_ask, signal, edge, gates, bought, votes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            datetime.now(timezone.utc).timestamp(),
            ticker,
            p_up,
            quotes.get("yes_ask"),
            quotes.get("no_ask"),
            signal,
            edge,
            json.dumps(gates),
            1 if bought else 0,
            None if votes is None else json.dumps(votes),
        ),
    )
