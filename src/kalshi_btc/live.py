"""Read the current paper-trading view from the local database."""

from datetime import datetime, timezone

from kalshi_btc.collector import open_paper_trade
from kalshi_btc.exits import floor_price
from kalshi_btc.gates import safe_signal, side_edge
from kalshi_btc.config import (
    EDGE_MARGIN,
    HOLD_POLL_SECONDS,
    MAX_MINUTES_LEFT,
    MIN_MINUTES_LEFT,
    POLL_SECONDS,
    SAFE_CHANCE,
    SAFE_EARLY_CHANCE,
    SAFE_MAX_MINUTES_LEFT,
)
from kalshi_btc.runner import collector_alive
from kalshi_btc.settings import load_exit_settings, load_next_scan, load_status


def _level(price, pct, direction):
    if price is None or pct is None:
        return None
    if direction == "stop":
        return price * (1 - pct / 100)
    return price * (1 + pct / 100)


def kalshi_up(yes_bid, yes_ask):
    """Kalshi's implied chance of Up: the midpoint of the live bid and ask.

    Rounded to a whole percent so the Up and Down sides add up to 100.
    """
    if yes_bid is None or yes_ask is None:
        return None
    if yes_bid <= 0 and yes_ask >= 1:
        return None
    return int((yes_bid + yes_ask) * 50 + 0.5 + 1e-6) / 100


def latest_live(conn):
    """Return the latest window view, hiding later predictions while a trade is open."""
    snapshot = conn.execute(
        "SELECT * FROM snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()
    status, detail = load_status(conn)
    stop_pct, take_pct, floor_on, _floor_gap = load_exit_settings(conn)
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
        "locked": False,
        "prior_trade": None,
        "age_seconds": None,
        "next_scan_ts": None,
        "seconds_to_scan": None,
        "poll_seconds": POLL_SECONDS,
        "heartbeat_fresh": collector_alive(conn),
    }
    now = datetime.now(timezone.utc).timestamp()
    next_scan = load_next_scan(conn)
    view["next_scan_ts"] = next_scan
    if next_scan is not None:
        view["seconds_to_scan"] = max(0.0, next_scan - now)
    if snapshot is None:
        view["action"] = describe_action(view)
        return view

    snapshot = dict(snapshot)
    quote = conn.execute(
        "SELECT * FROM live_quotes WHERE ticker = ?", (snapshot["ticker"],)
    ).fetchone()
    quote_open = quote is not None and (
        quote["mins_left"] is None or quote["mins_left"] > 0
    )
    # A closed book prints bid 0.00 / ask 1.00. Keep the last open reading
    # until the next scan writes the new window.
    if quote_open and quote["ts"] >= snapshot["ts"]:
        for name in ("yes_bid", "yes_ask", "no_bid", "no_ask", "mins_left"):
            if quote[name] is not None:
                snapshot[name] = quote[name]
    view["snapshot"] = snapshot
    view["age_seconds"] = max(0.0, now - snapshot["ts"])
    prior = conn.execute(
        """
        SELECT side, price, pnl, exit_reason, exit_price, ts FROM paper_trades
        WHERE ticker = ?
        """,
        (snapshot["ticker"],),
    ).fetchone()
    view["prior_trade"] = None if prior is None else dict(prior)
    trade = open_paper_trade(conn, snapshot["ticker"])
    first_buy = conn.execute(
        """
        SELECT ts, signal FROM snapshots
        WHERE ticker = ? AND signal IN ('UP', 'DOWN')
        ORDER BY ts ASC
        LIMIT 1
        """,
        (snapshot["ticker"],),
    ).fetchone()
    mins = snapshot.get("mins_left")
    window_open = mins is not None and mins > 0
    trade_closed = prior is not None and prior["pnl"] is not None
    later_than_buy = first_buy is not None and snapshot["ts"] > first_buy["ts"]

    # After the buy call, stay off new predictions until this window ends.
    # Hold checks refresh the bid on the buy snapshot, so the buy row can
    # remain the latest scan while the trade is open.
    if trade is not None and window_open:
        view["locked"] = True
        trade = dict(trade)
        bid = snapshot["yes_bid"] if trade["side"] == "UP" else snapshot["no_bid"]
        from kalshi_btc.stake import trade_count

        count = trade_count(trade)
        fee = trade.get("fee") or 0
        view["holding"] = {
            "side": trade["side"],
            "price": trade["price"],
            "bid": bid,
            "count": count,
            "paid": count * trade["price"] + fee,
            "budget": trade.get("budget"),
            "kalshi_up": kalshi_up(snapshot.get("yes_bid"), snapshot.get("yes_ask")),
            "stop_price": _level(trade["price"], stop_pct, "stop"),
            "take_price": _level(trade["price"], take_pct, "take"),
            "peak_bid": trade.get("peak_bid"),
            "floor_on": floor_on,
            "floor_price": floor_price(trade.get("peak_bid")) if floor_on else None,
        }
    elif window_open and (trade_closed or later_than_buy):
        view["locked"] = True
    if view["holding"] is not None or view["locked"]:
        view["poll_seconds"] = HOLD_POLL_SECONDS
    if view["seconds_to_scan"] is None:
        poll = view["poll_seconds"]
        view["seconds_to_scan"] = max(0.0, poll - view["age_seconds"])
        view["next_scan_ts"] = now + view["seconds_to_scan"]
    from kalshi_btc.shadow import ENTRY_RULES, buy_limits, load_entry_rule

    rule = load_entry_rule(conn).get("rule", "safe90")
    snapshot_now = view.get("snapshot") or {}
    mins_now = snapshot_now.get("mins_left")
    trade = buy_limits(
        rule,
        mins_now,
        snapshot_now.get("p_up"),
        snapshot_now.get("yes_ask"),
        snapshot_now.get("no_ask"),
        snapshot_now.get("spot"),
        snapshot_now.get("strike"),
        snapshot_now.get("chart_side"),
        snapshot_now.get("trend"),
    )
    chance, max_mins = trade["chance"], trade["max_mins"]
    view["entry_rule"] = {
        "rule": rule,
        "chance": chance,
        "max_mins": max_mins,
        "max_ask": trade["max_ask"],
        "min_ask": trade["min_ask"],
        "margin": trade["margin"],
        "require_edge": trade["require_edge"],
        "late_chance": chance if mins_now is not None and mins_now <= SAFE_MAX_MINUTES_LEFT else 0.80,
        "early_chance": (ENTRY_RULES.get(rule) or {}).get("early_chance"),
    }
    from kalshi_btc.stake import lose_streak, paper_budget

    view["buy_in"] = paper_budget(conn)
    view["lose_streak"] = lose_streak(conn)
    view["action"] = describe_action(view)
    return view


def _money(value):
    if value is None:
        return "n/a"
    if abs(value * 100 - round(value * 100)) > 1e-9:
        return f"{value:.3f}"
    return f"{value:.2f}"


def _ask_range(entry):
    if entry.get("min_ask") is not None:
        return f"from {entry['min_ask']:.2f} to {entry['max_ask']:.2f}"
    return f"of {entry['max_ask']:.2f} or less"


def _ask_range_text(entry):
    high = entry.get("max_ask")
    low = entry.get("min_ask")
    if low is not None:
        return f"The ask has to be from {low:.2f} to {high:.2f}, so Kalshi also favors that side."
    return f"The ask has to be {high:.2f} or less."


def _pct(value):
    return "n/a" if value is None else f"{value:.0%}"


def _gap_text(spot, strike):
    if spot is None or strike is None:
        return "The distance to the target is unknown."
    gap = spot - strike
    if abs(gap) < 1:
        return "BTC is sitting on the target."
    if gap > 0:
        return f"BTC is ${gap:,.0f} above the target, so Up is currently ahead."
    return f"BTC is ${abs(gap):,.0f} below the target, so Down is currently ahead."


def _chart_text(chart):
    return {
        "UP": "Coinbase has been rising over the last 5 and 15 minutes.",
        "DOWN": "Coinbase has been falling over the last 5 and 15 minutes.",
        "FLAT": "Coinbase has not made a clear move over the last 5 and 15 minutes.",
    }.get(chart, "The Coinbase chart is not clear yet.")


def _pattern_text(pattern):
    return {
        "UP": "The last few 1-minute closes are still lifting.",
        "DOWN": "The last few 1-minute closes are still slipping.",
        "FLAT": "The last few 1-minute closes are not making a clear pattern.",
    }.get(pattern, "The short pattern is not clear yet.")


def _edge_text(chance, ask):
    edge = side_edge(chance, ask)
    if edge is None:
        return "The bot could not compare the chance with the ask and fee."
    return (
        f"Chance {_pct(chance)}, ask {_money(ask)}, edge {edge:+.0%} "
        f"after the fee. A main buy needs at least {SAFE_CHANCE:.0%} "
        f"and an ask of 88 cents or less."
    )


def _watch_only(view):
    prior = view.get("prior_trade")
    if not prior or prior.get("pnl") is None:
        return ""
    reason = prior.get("exit_reason") or "settlement"
    return (
        f" This window already closed a paper {prior['side']} trade on {reason}, "
        "so a new buy will not open here."
    )


def describe_action(view):
    """Say what the bot is seeing, thinking, and what the panel should do."""
    snapshot = view.get("snapshot")
    holding = view.get("holding")
    if snapshot is None:
        return {
            "label": "WAITING",
            "tone": "wait",
            "headline": "Waiting for the first scan",
            "seeing": "No open Kalshi window has been read yet.",
            "thinking": "Start the bot so it can read the 15-minute BTC market.",
            "why": [
                "The panel looks at the open Kalshi BTC 15-minute window.",
                "Each scan reads BTC, the target price, the chart, and both contract prices.",
            ],
        }

    mins = snapshot.get("mins_left")
    chart = snapshot.get("chart_side") or "FLAT"
    pattern = snapshot.get("pattern") or "FLAT"
    p_up = snapshot.get("p_up")
    p_down = None if p_up is None else 1.0 - p_up
    spot = snapshot.get("spot")
    strike = snapshot.get("strike")

    if holding is not None:
        bid = holding.get("bid")
        stop = holding.get("stop_price")
        take = holding.get("take_price")
        count = holding.get("count") or 1
        paid = holding.get("paid")
        paid_text = "" if paid is None else f" Paid ${paid:.2f} for {count} contracts."
        seeing = (
            f"You are looking at an open paper {holding['side']} trade, "
            f"bought at {_money(holding['price'])}.{paid_text} "
            f"The current sell price, the bid, is {_money(bid)}."
        )
        if bid is not None and stop is not None and 0 < bid <= stop:
            return {
                "label": "SELL",
                "tone": "sell",
                "headline": "Sell this paper trade",
                "seeing": seeing,
                "thinking": (
                    f"The bid reached the stop at {_money(stop)}. "
                    "Later predictions stay hidden until the trade is closed."
                ),
                "why": [
                    "Stop loss is a percent of the buy-in price.",
                    "The bot checks the bid on every scan.",
                ],
            }
        floor = holding.get("floor_price")
        armed = holding.get("floor_on") and floor is not None
        if armed and bid is not None and bid <= floor:
            return {
                "label": "SELL",
                "tone": "sell",
                "headline": "Sell this paper trade",
                "seeing": seeing,
                "thinking": (
                    f"The bid fell back to the rising floor at {_money(floor)}. "
                    "Later predictions stay hidden until the trade is closed."
                ),
                "why": [
                    "The rising floor stays 10 cents under the highest sell price.",
                    "The bot checks the bid while the trade is open.",
                ],
            }
        if not armed and bid is not None and take is not None and bid >= take:
            return {
                "label": "SELL",
                "tone": "sell",
                "headline": "Sell this paper trade",
                "seeing": seeing,
                "thinking": (
                    f"The bid reached take profit at {_money(take)}. "
                    "Later predictions stay hidden until the trade is closed."
                ),
                "why": [
                    "Take profit is a percent of the buy-in price.",
                    "The bot checks the bid on every scan.",
                ],
            }
        if armed:
            exit_text = f"Stop is {_money(stop)}. Rising floor is {_money(floor)}."
        elif holding.get("floor_on") and take is not None:
            exit_text = (
                f"Stop is {_money(stop)}. Take profit at {_money(take)} starts the rising floor."
            )
        else:
            exit_text = f"Stop is {_money(stop)}. Take profit is {_money(take)}."
        return {
            "label": "HOLD",
            "tone": "hold",
            "headline": "Hold the open paper trade",
            "seeing": seeing,
            "thinking": (
                "Watching Kalshi's live price for your exit. "
                "Later buy predictions stay hidden until this trade sells or the window closes."
            ),
            "why": [
                exit_text,
                "A small dip after the buy is normal. The bot sells only on the exit prices or at window close.",
            ],
        }

    if view.get("locked"):
        prior = view.get("prior_trade") or {}
        if prior.get("pnl") is not None:
            reason = prior.get("exit_reason") or "settlement"
            return {
                "label": "SOLD",
                "tone": "wait",
                "headline": "This window already sold",
                "seeing": (
                    f"The paper {prior.get('side')} trade already sold on {reason}."
                ),
                "thinking": "No new buy until the next 15-minute window.",
                "why": [],
            }
        return {
            "label": "HOLD",
            "tone": "hold",
            "headline": "Hold the open paper trade",
            "seeing": "Predictions stay hidden after the buy call.",
            "thinking": "Hold until the sell, or until this window ends.",
            "why": [],
        }

    seeing = (
        f"This is the open Kalshi 15-minute BTC window. "
        f"Up pays if the window settles at or above {_money_spot(strike)}. "
        f"Down pays if it settles below that target. "
        f"{_gap_text(spot, strike)} "
        f"The bot's chance of Up is {_pct(p_up)}, so Down is {_pct(p_down)}. "
        f"{_chart_text(chart)} "
        f"{_pattern_text(pattern)}"
    )
    favored = "Up" if (p_up or 0) >= 0.5 else "Down"
    favored_p = p_up if favored == "Up" else p_down

    def result(label, tone, headline, thinking, why):
        return {
            "label": label,
            "tone": tone,
            "headline": headline,
            "seeing": seeing,
            "thinking": thinking + _watch_only(view),
            "why": why,
        }

    if mins is None or mins <= 0:
        return result(
            "WAIT",
            "wait",
            "This window is closed",
            "Waiting for the next 15-minute Kalshi market to open.",
            ["No buy happens after the window closes.", "The next scan looks for the new window."],
        )
    if mins > MAX_MINUTES_LEFT:
        return result(
            "DO NOT BUY",
            "wait",
            "Watching the open of the window",
            (
                f"{mins:.1f} minutes are left. Buys start at {MAX_MINUTES_LEFT:.1f} minutes left, "
                "because the opening target can post a little late."
            ),
            [
                "The large number is the action, not a prediction that a side will win.",
                "Kalshi prices on this panel are what a contract costs, not the bot's call.",
            ],
        )
    if mins < MIN_MINUTES_LEFT:
        return result(
            "DO NOT BUY",
            "wait",
            "Watching the close of the window",
            (
                f"{mins:.1f} minutes are left. Buys stop at {MIN_MINUTES_LEFT:.1f} minutes left, "
                "because settlement uses the average of the final minute."
            ),
            [
                "The model still updates, but the bot does not open a new paper trade this late.",
                "Kalshi prices here are contract costs, not the bot's prediction.",
            ],
        )
    yes_ask = snapshot.get("yes_ask")
    no_ask = snapshot.get("no_ask")
    entry = view.get("entry_rule") or {}
    min_chance = entry.get("chance", SAFE_CHANCE)
    max_mins = entry.get("max_mins", SAFE_MAX_MINUTES_LEFT)
    signal, edge = safe_signal(
        p_up,
        yes_ask,
        no_ask,
        spot,
        strike,
        mins,
        margin=entry.get("margin"),
        min_chance=min_chance,
        max_mins=max_mins,
        max_ask=entry.get("max_ask"),
        require_edge=entry.get("require_edge", True),
        min_ask=entry.get("min_ask"),
    )
    if signal == "UP":
        return result(
            "BUY UP",
            "up",
            "Paper-buy the Up contract",
            (
                f"Up clears the high-accuracy buy. {_edge_text(p_up, yes_ask)} "
                "BUY UP means the suggested paper trade is Up. It does not place a Kalshi order."
            ),
            [
                f"The main buy needs at least {min_chance:.0%} and BTC on that side of the target.",
                (
                    _ask_range_text(entry)
                    if entry.get("max_ask") is not None
                    else "The ask plus the fee still has to leave room under that chance."
                ),
                _gap_text(spot, strike),
            ],
        )
    if signal == "DOWN":
        return result(
            "BUY DOWN",
            "down",
            "Paper-buy the Down contract",
            (
                f"Down clears the high-accuracy buy. {_edge_text(p_down, no_ask)} "
                "BUY DOWN means the suggested paper trade is Down. It does not place a Kalshi order."
            ),
            [
                f"The main buy needs at least {min_chance:.0%} and BTC on that side of the target.",
                (
                    _ask_range_text(entry)
                    if entry.get("max_ask") is not None
                    else "The ask plus the fee still has to leave room under that chance."
                ),
                _gap_text(spot, strike),
            ],
        )
    favored_ask = yes_ask if favored == "Up" else no_ask
    wait_reason = (
        f"The main buy waits until {max_mins:.0f} minutes are left."
        if mins > max_mins
        else (
            (
                f"Before 8 minutes left, the main buy needs {favored} at least {min_chance:.0%}, "
                "BTC on that side of the target, "
                + (
                    f"and an ask {_ask_range(entry)}."
                    if entry.get("max_ask") is not None
                    else "and a price that still pays after the fee."
                )
            )
            if entry.get("early_chance") and mins > SAFE_MAX_MINUTES_LEFT
            else (
                f"The main buy needs {favored} at least {min_chance:.0%}, BTC on that side of the target, "
                f"and an ask {_ask_range(entry)}."
                if entry.get("max_ask") is not None
                else f"The main buy needs {favored} at least {min_chance:.0%}, BTC on that side of the target, and a price that still pays after the fee."
            )
        )
    )
    return result(
        "DO NOT BUY",
        "wait",
        "No paper buy on this scan",
        (
            f"{_edge_text(favored_p, favored_ask)} "
            f"The bot currently favors {favored} at {_pct(favored_p)}. "
            f"Would pick {favored} at {_money(favored_ask)}. {wait_reason}"
        ),
        [
            "DO NOT BUY is the action. The Up percent is the model's chance, not a buy signal.",
            _gap_text(spot, strike),
            _chart_text(chart),
            _pattern_text(pattern),
            (
                "The desk skips the window unless the call is sure enough, BTC is on that side, and the price still pays."
            ),
        ],
    )


def _money_spot(value):
    return "n/a" if value is None else f"{value:,.0f}"
