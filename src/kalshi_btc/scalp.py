"""Paper tests of $3, $4, and $5 buys.

This stays apart from the normal paper desk. It uses the same buy calls.
The first three tests sell at +$1 or -$1. The fourth puts $5 in, aims for
+$2, and uses the same -$1 stop. The fifth puts $5 in and uses the same
stop, take profit, and rising floor as the paper desk. The sixth puts $5 in,
aims for +$1, and waits until the loss reaches $2 before selling.
Two extra tests sit on the Extra tab: one rides to the window close, and
one reverse mode that opens with the main high-accuracy buy, then flips only
when the other side is priced, confirmed, and worth more than holding.
"""

from datetime import datetime, timezone

from kalshi_btc import config
from kalshi_btc.exits import decide_exit, stop_price, take_price
from kalshi_btc.fees import taker_fee
from kalshi_btc.gates import priced_signal
from kalshi_btc.predictor import chart_confirms

# budget, profit target, stop loss. All values are dollars.
EXPERIMENTS = (
    (3.0, 1.0, 1.0),
    (4.0, 1.0, 1.0),
    (5.0, 1.0, 1.0),
    (5.0, 2.0, 1.0),
    (5.0, 1.0, 2.0),
)
FLOOR_BUDGET = 5.0
TARGET = 1.0
# Extra paper grid. These stay off the main Scalp board.
EXTRA_BUDGETS = (3.0, 4.0, 5.0)
EXTRA_TAKES = (0.5, 1.0, 1.5, 2.0)
EXTRA_STOPS = (0.5, 1.0, 1.5, 2.0)
HOLD_BUDGET = 5.0
HOLD_TARGET = -1.0
HOLD_STOP = -1.0
REVERSE_BUDGET = 5.0
REVERSE_TARGET = -2.0
REVERSE_STOP = -2.0
REVERSE_MIN_MINUTES = 3.0
REVERSE_MAX_MINUTES = 14.0
REVERSE_MIN_ASK = 0.20
REVERSE_MAX_ASK = 0.75
REVERSE_EDGE = 0.25


def contracts_for_budget(price, budget):
    """How many contracts fit in the budget, including the buy fee."""
    if price is None or not 0 < price < 1 or budget <= 0:
        return 0
    best = 0
    count = 1
    while True:
        fee = taker_fee(price, count)
        if fee is None or count * price + fee > budget + 1e-9:
            return best
        best = count
        count += 1


def paid_for(price, count):
    fee = taker_fee(price, count)
    if fee is None or count <= 0:
        return None, None
    return count * price + fee, fee


def pnl_if_sold(price, fee, count, bid):
    """Money made if the whole position is sold at `bid`."""
    sell_fee = taker_fee(bid, count)
    if sell_fee is None:
        return None, None
    return count * bid - count * price - fee - sell_fee, sell_fee


def exit_levels(price, fee, count, target=TARGET, stop_loss=TARGET):
    """Sell prices that first reach the profit target and the stop."""
    take = stop = None
    start = int(round(price * 100))
    for cents in range(start, 100):
        bid = cents / 100
        made, _sell_fee = pnl_if_sold(price, fee, count, bid)
        if made is not None and made + 1e-9 >= target:
            take = bid
            break
    for cents in range(start, 0, -1):
        bid = cents / 100
        made, _sell_fee = pnl_if_sold(price, fee, count, bid)
        if made is not None and made - 1e-9 <= -stop_loss:
            stop = bid
            break
    return take, stop


def open_scalp_buys(conn, ticker, side, price):
    """Open the dollar tests for one paper buy."""
    opened = []
    now = datetime.now(timezone.utc).timestamp()
    for budget, target, stop_loss in EXPERIMENTS:
        existing = conn.execute(
            """
            SELECT ticker FROM scalp_trades
            WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
            """,
            (ticker, budget, target, stop_loss),
        ).fetchone()
        if existing:
            continue
        count = contracts_for_budget(price, budget)
        paid, fee = paid_for(price, count)
        if not count or paid is None:
            continue
        take, stop = exit_levels(price, fee, count, target, stop_loss)
        conn.execute(
            """
            INSERT INTO scalp_trades(
                ticker, budget, target, stop_loss, ts, side, count, price, fee, paid,
                take_price, stop_price
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticker,
                budget,
                target,
                stop_loss,
                now,
                side,
                count,
                price,
                fee,
                paid,
                take,
                stop,
            ),
        )
        opened.append(
            {
                "budget": budget,
                "target": target,
                "count": count,
                "price": price,
                "fee": fee,
                "paid": paid,
                "take_price": take,
                "stop_price": stop,
            }
        )
    opened.extend(_open_floor_buy(conn, ticker, side, price, now))
    opened.extend(_open_extra_buys(conn, ticker, side, price, now))
    opened.extend(_open_style_buy(conn, ticker, side, price, now, HOLD_BUDGET, HOLD_TARGET, HOLD_STOP, "hold"))
    opened.extend(
        _open_style_buy(conn, ticker, side, price, now, REVERSE_BUDGET, REVERSE_TARGET, REVERSE_STOP, "reverse")
    )
    return opened


def extra_experiments():
    """Dollar combinations that are not already on the main Scalp board."""
    main = set(EXPERIMENTS)
    combos = []
    for budget in EXTRA_BUDGETS:
        for target in EXTRA_TAKES:
            for stop_loss in EXTRA_STOPS:
                if (budget, target, stop_loss) not in main:
                    combos.append((budget, target, stop_loss))
    return combos


def _open_extra_buys(conn, ticker, side, price, now):
    opened = []
    for budget, target, stop_loss in extra_experiments():
        existing = conn.execute(
            """
            SELECT ticker FROM scalp_trades
            WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
            """,
            (ticker, budget, target, stop_loss),
        ).fetchone()
        if existing:
            continue
        count = contracts_for_budget(price, budget)
        paid, fee = paid_for(price, count)
        if not count or paid is None:
            continue
        take, stop = exit_levels(price, fee, count, target, stop_loss)
        conn.execute(
            """
            INSERT INTO scalp_trades(
                ticker, budget, target, stop_loss, ts, side, count, price, fee, paid,
                take_price, stop_price, style
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'extra')
            """,
            (
                ticker,
                budget,
                target,
                stop_loss,
                now,
                side,
                count,
                price,
                fee,
                paid,
                take,
                stop,
            ),
        )
        opened.append({"budget": budget, "target": target, "stop_loss": stop_loss, "paid": paid})
    return opened


def maybe_open_reverse(conn, ticker, side, price):
    """Open the reverse test on its own price-test buy, once per window."""
    if side not in ("UP", "DOWN") or price is None:
        return []
    return _open_style_buy(
        conn,
        ticker,
        side,
        price,
        datetime.now(timezone.utc).timestamp(),
        REVERSE_BUDGET,
        REVERSE_TARGET,
        REVERSE_STOP,
        "reverse",
    )


def _open_style_buy(conn, ticker, side, price, now, budget, target, stop_loss, style):
    existing = conn.execute(
        """
        SELECT ticker FROM scalp_trades
        WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
        """,
        (ticker, budget, target, stop_loss),
    ).fetchone()
    if existing:
        return []
    count = contracts_for_budget(price, budget)
    paid, fee = paid_for(price, count)
    if not count or paid is None:
        return []
    conn.execute(
        """
        INSERT INTO scalp_trades(
            ticker, budget, target, stop_loss, ts, side, count, price, fee, paid,
            take_price, stop_price, style
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
        """,
        (ticker, budget, target, stop_loss, now, side, count, price, fee, paid, style),
    )
    return [{"budget": budget, "target": target, "stop_loss": stop_loss, "style": style, "paid": paid}]


def _open_floor_buy(conn, ticker, side, price, now):
    existing = conn.execute(
        """
        SELECT ticker FROM scalp_trades
        WHERE ticker = ? AND budget = ? AND target = 0
        """,
        (ticker, FLOOR_BUDGET),
    ).fetchone()
    if existing:
        return []
    count = contracts_for_budget(price, FLOOR_BUDGET)
    paid, fee = paid_for(price, count)
    if not count or paid is None:
        return []
    conn.execute(
        """
        INSERT INTO scalp_trades(
            ticker, budget, target, stop_loss, ts, side, count, price, fee, paid,
            take_price, stop_price, style
        ) VALUES (?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, 'floor')
        """,
        (
            ticker,
            FLOOR_BUDGET,
            now,
            side,
            count,
            price,
            fee,
            paid,
            take_price(price, config.TAKE_PROFIT_PCT),
            stop_price(price, config.STOP_LOSS_PCT),
        ),
    )
    return [{"budget": FLOOR_BUDGET, "target": 0.0, "count": count, "paid": paid}]


def open_scalp_trades(conn, ticker=None):
    if ticker is None:
        return conn.execute(
            """
            SELECT * FROM scalp_trades
            WHERE pnl IS NULL
            ORDER BY ts DESC, budget, target
            """
        ).fetchall()
    return conn.execute(
        """
        SELECT * FROM scalp_trades
        WHERE ticker = ? AND pnl IS NULL
        ORDER BY budget, target
        """,
        (ticker,),
    ).fetchall()


def maybe_exit_scalps(conn, ticker, yes_bid, no_bid):
    """Sell any open scalp test that hits its profit target or its stop."""
    closed = []
    for trade in open_scalp_trades(conn, ticker):
        bid = yes_bid if trade["side"] == "UP" else no_bid
        if bid is None or not 0 < bid < 1:
            continue
        made, sell_fee = pnl_if_sold(trade["price"], trade["fee"], trade["count"], bid)
        if made is None:
            continue
        target = float(trade["target"])
        stop_loss = float(trade["stop_loss"])
        style = trade["style"] if "style" in trade.keys() else "dollar"
        if style in ("hold", "reverse"):
            continue
        if style == "floor":
            reason, peak, _floor = decide_exit(
                trade["price"],
                bid,
                trade["peak_bid"] if "peak_bid" in trade.keys() else None,
                config.STOP_LOSS_PCT,
                config.TAKE_PROFIT_PCT,
            )
            if peak != (trade["peak_bid"] if "peak_bid" in trade.keys() else None):
                conn.execute(
                    """
                    UPDATE scalp_trades SET peak_bid = ?
                    WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
                    """,
                    (peak, ticker, trade["budget"], trade["target"], trade["stop_loss"]),
                )
            if reason is None:
                continue
        elif made + 1e-9 >= target:
            reason = "TAKE PROFIT"
        elif made - 1e-9 <= -stop_loss:
            reason = "STOP LOSS"
        else:
            continue
        conn.execute(
            """
            UPDATE scalp_trades
            SET exit_price = ?, exit_fee = ?, exit_reason = ?, exit_ts = ?, pnl = ?
            WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
            """,
            (
                bid,
                sell_fee,
                reason,
                datetime.now(timezone.utc).timestamp(),
                made,
                ticker,
                trade["budget"],
                trade["target"],
                trade["stop_loss"],
            ),
        )
        closed.append(
            {
                "budget": trade["budget"],
                "target": target,
                "stop_loss": stop_loss,
                "style": style,
                "side": trade["side"],
                "exit_price": bid,
                "reason": reason,
                "pnl": made,
            }
        )
    return closed


def settle_scalps(conn, ticker, result):
    """Close any scalp test still open when the window settles."""
    settled = []
    for trade in open_scalp_trades(conn, ticker):
        won = (trade["side"] == "UP" and result == "yes") or (
            trade["side"] == "DOWN" and result == "no"
        )
        payout = 1.0 if won else 0.0
        banked = float(trade["banked"]) if "banked" in trade.keys() and trade["banked"] is not None else 0.0
        pnl = banked + payout * trade["count"] - trade["paid"]
        conn.execute(
            """
            UPDATE scalp_trades
            SET result = ?, pnl = ?, exit_reason = 'SETTLEMENT', exit_ts = ?
            WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
            """,
            (
                result,
                pnl,
                datetime.now(timezone.utc).timestamp(),
                ticker,
                trade["budget"],
                trade["target"],
                trade["stop_loss"],
            ),
        )
        settled.append({"budget": trade["budget"], "target": trade["target"], "pnl": pnl})
    return settled


def _row_value(trade, key, default=None):
    if key in trade.keys() and trade[key] is not None:
        return trade[key]
    return default


def reverse_choice(trade, yes_bid, no_bid, yes_ask, no_ask, context):
    """Return the opposite side when a reverse is worth more than riding it out."""
    if context is None or int(_row_value(trade, "reversed", 0)):
        return None
    mins = context.get("mins")
    p_up = context.get("p_up")
    spot = context.get("spot")
    strike = context.get("strike")
    chart_side = context.get("chart_side")
    pattern = context.get("pattern")
    if mins is None or not REVERSE_MIN_MINUTES <= mins <= REVERSE_MAX_MINUTES:
        return None
    side = trade["side"]
    opposite = "DOWN" if side == "UP" else "UP"
    bid = yes_bid if side == "UP" else no_bid
    ask = no_ask if opposite == "DOWN" else yes_ask
    if bid is None or ask is None or not 0 < bid < 1 or not REVERSE_MIN_ASK <= ask <= REVERSE_MAX_ASK:
        return None
    made, sell_fee = pnl_if_sold(trade["price"], trade["fee"], trade["count"], bid)
    if made is None or made >= 0:
        return None
    signal, _edge = priced_signal(p_up, yes_ask, no_ask)
    if signal != opposite:
        return None
    if not chart_confirms(opposite, chart_side, pattern):
        return None
    if spot is None or strike is None:
        return None
    if opposite == "UP" and spot < strike:
        return None
    if opposite == "DOWN" and spot > strike:
        return None
    p_hold = p_up if side == "UP" else (None if p_up is None else 1.0 - p_up)
    p_opp = None if p_hold is None else 1.0 - p_hold
    if p_opp is None:
        return None
    proceeds = trade["count"] * bid - sell_fee
    new_count = contracts_for_budget(ask, proceeds)
    new_paid, _new_fee = paid_for(ask, new_count)
    if not new_count or new_paid is None:
        return None
    hold_ev = p_hold * trade["count"] - trade["paid"]
    reverse_ev = proceeds - trade["paid"] - new_paid + p_opp * new_count
    if reverse_ev + 1e-9 < hold_ev + REVERSE_EDGE:
        return None
    return {
        "side": opposite,
        "bid": bid,
        "ask": ask,
        "sell_fee": sell_fee,
        "made": made,
        "count": new_count,
        "paid": new_paid,
        "fee": _new_fee,
        "hold_ev": hold_ev,
        "reverse_ev": reverse_ev,
    }


def maybe_reverse_scalps(conn, ticker, yes_bid, no_bid, yes_ask, no_ask, context):
    """Flip the reverse test only when the calculated reverse beats holding."""
    flipped = []
    for trade in open_scalp_trades(conn, ticker):
        style = trade["style"] if "style" in trade.keys() else "dollar"
        if style != "reverse":
            continue
        choice = reverse_choice(trade, yes_bid, no_bid, yes_ask, no_ask, context)
        if choice is None:
            continue
        conn.execute(
            """
            UPDATE scalp_trades
            SET side = ?, count = ?, price = ?, fee = ?, paid = ?,
                banked = ?, reversed = 1, exit_price = ?, exit_fee = ?, exit_reason = ?
            WHERE ticker = ? AND budget = ? AND target = ? AND stop_loss = ?
            """,
            (
                choice["side"],
                choice["count"],
                choice["ask"],
                choice["fee"],
                choice["paid"],
                choice["made"],
                choice["bid"],
                choice["sell_fee"],
                "REVERSE",
                ticker,
                trade["budget"],
                trade["target"],
                trade["stop_loss"],
            ),
        )
        flipped.append(choice)
    return flipped
