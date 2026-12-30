"""Scan the open BTC 15-minute market, log a snapshot, and maybe paper trade.

This module never sends an order to Kalshi.
"""

from datetime import datetime, timezone

import requests

from kalshi_btc import config
from kalshi_btc.chart import chart_bias, chart_pattern
from kalshi_btc.config import (
    MAX_MINUTES_LEFT,
    MAX_PROB,
    MIN_MINUTES_LEFT,
    MIN_PROB,
)
from kalshi_btc.fees import taker_fee
from kalshi_btc.market_data import (
    coinbase_closes,
    coinbase_sigma_per_minute,
    coinbase_spot,
    market_by_ticker,
    open_btc_market,
    orderbook_quotes,
    quotes_from_market,
)
from kalshi_btc.predictor import choose_signal, predict_up
from kalshi_btc import broker
from kalshi_btc.exits import decide_exit
from kalshi_btc.scalp import (
    maybe_exit_scalps,
    maybe_reverse_scalps,
    open_scalp_buys,
    open_scalp_trades,
    settle_scalps,
)
from kalshi_btc.settings import apply_exit_settings
from kalshi_btc.trade_log import exit_detail
from kalshi_btc.train import apply_trained


def write_paper_log(conn, ticker, event, detail):
    conn.execute(
        "INSERT INTO paper_log(ts, ticker, event, detail) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).timestamp(), ticker, event, detail),
    )


def _mins_left(close_time):
    close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    return (close - datetime.now(timezone.utc)).total_seconds() / 60


_CLOSE_TIMES = {}


def _quotes(ticker, market=None):
    """Prefer the live order book; fall back to the market summary."""
    try:
        return orderbook_quotes(ticker)
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        print(f"{ticker}  order book unavailable ({exc}), using summary price")
        return quotes_from_market(market if market is not None else market_by_ticker(ticker))


def scan_once(conn):
    apply_exit_settings(conn)
    market = open_btc_market()
    if market is None:
        print("No open KXBTC15M market")
        return None

    ticker = market["ticker"]
    _CLOSE_TIMES[ticker] = market["close_time"]
    mins = _mins_left(market["close_time"])
    strike = market.get("floor_strike")

    conn.execute(
        "INSERT OR IGNORE INTO results(ticker, result, rules) VALUES (?, NULL, ?)",
        (ticker, market.get("rules_primary") or ""),
    )

    if strike in (None, ""):
        conn.commit()
        print(f"{ticker}  target not posted yet")
        return None

    strike = float(strike)
    spot = coinbase_spot()
    sigma = coinbase_sigma_per_minute()
    closes = coinbase_closes()
    chart_side = chart_bias(closes, sigma)
    pattern = chart_pattern(closes)
    p_up = apply_trained(conn, predict_up(spot, strike, mins, sigma), mins, chart_side)
    # Read prices last so a paper fill uses the freshest quote.
    quotes = _quotes(ticker, market)
    yes_bid, yes_ask = quotes["yes_bid"], quotes["yes_ask"]
    no_bid, no_ask = quotes["no_bid"], quotes["no_ask"]

    tradable = MIN_MINUTES_LEFT <= mins <= MAX_MINUTES_LEFT
    if tradable:
        signal, edge = choose_signal(
            p_up,
            MIN_PROB,
            MAX_PROB,
            chart_side=chart_side,
            spot=spot,
            strike=strike,
            pattern=pattern,
        )
    else:
        signal, edge = "SKIP", None

    conn.execute(
        """
        INSERT INTO snapshots(
            ts, ticker, spot, strike, mins_left, sigma,
            yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side, pattern
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            datetime.now(timezone.utc).timestamp(),
            ticker,
            spot,
            strike,
            mins,
            sigma,
            yes_bid,
            yes_ask,
            no_bid,
            no_ask,
            p_up,
            signal,
            edge,
            chart_side,
            pattern,
        ),
    )

    holding = open_paper_trade(conn, ticker)
    paper = None
    if holding is None and signal in ("UP", "DOWN"):
        paper = maybe_paper_trade(conn, ticker, signal, p_up, yes_ask, no_ask)
        if paper is not None:
            broker.on_signal(conn, ticker, signal, yes_ask if signal == "UP" else no_ask)

    exit_trade = maybe_exit_trade(conn, ticker, yes_bid, no_bid)
    scalp_exits = maybe_exit_scalps(conn, ticker, yes_bid, no_bid)
    maybe_reverse_scalps(
        conn,
        ticker,
        yes_bid,
        no_bid,
        yes_ask,
        no_ask,
        {
            "p_up": p_up,
            "chart_side": chart_side,
            "pattern": pattern,
            "spot": spot,
            "strike": strike,
            "mins": mins,
        },
    )
    conn.commit()
    already = conn.execute(
        "SELECT side, pnl FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone()

    if paper:
        p_text = "n/a" if p_up is None else f"{p_up:.0%}"
        yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
        buy = {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(signal, "DO NOT BUY")
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"BTC {spot:,.2f} vs {strike:,.2f}  "
            f"model Up {p_text}  Up ask {yes_text}  chart {chart_side}"
        )
        print(f"  {buy}")
        print(f"  paper {paper['side']} 1 @ {paper['price']:.2f}  fee {paper['fee']:.2f}")
        print(f"  {paper['detail']}")
    elif holding is not None:
        bid = yes_bid if holding["side"] == "UP" else no_bid
        bid_text = "n/a" if bid is None else f"{bid:.2f}"
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"holding {holding['side']} @ {holding['price']:.2f}  bid {bid_text}"
        )
        print("  waiting for stop, take profit, or window close")
    elif already is not None:
        print(f"{ticker}  {mins:4.1f}m left  already traded this window")
        print("  waiting for the window to close")
    else:
        p_text = "n/a" if p_up is None else f"{p_up:.0%}"
        yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
        buy = {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(signal, "DO NOT BUY")
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"BTC {spot:,.2f} vs {strike:,.2f}  "
            f"model Up {p_text}  Up ask {yes_text}  chart {chart_side}"
        )
        print(f"  {buy}")
    if exit_trade:
        print(
            f"  paper SELL {exit_trade['side']} @ {exit_trade['exit_price']:.2f}  "
            f"{exit_trade['reason']}  pnl ${exit_trade['pnl']:.2f}"
        )
        print(f"  {exit_trade['detail']}")
    _print_scalp_exits(scalp_exits)
    return {"ticker": ticker, "signal": signal, "p_up": p_up}


def open_any_paper_trade(conn):
    """Return the open paper trade, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts, peak_bid FROM paper_trades
        WHERE pnl IS NULL
        ORDER BY ts DESC
        LIMIT 1
        """
    ).fetchone()


def check_hold(conn):
    """Refresh the held contract price and sell if stop or take profit hits."""
    apply_exit_settings(conn)
    trade = open_any_paper_trade(conn)
    paper_open = trade is not None
    if trade is None:
        live = broker.open_live_trade(conn, broker.load_broker(conn)["env"])
        scalps = open_scalp_trades(conn)
        if live is None and not scalps:
            return None
        trade = live if live is not None else scalps[0]

    ticker = trade["ticker"]
    market = None
    if ticker not in _CLOSE_TIMES:
        market = market_by_ticker(ticker)
        if market.get("close_time"):
            _CLOSE_TIMES[ticker] = market["close_time"]
    close_time = _CLOSE_TIMES.get(ticker)
    mins = _mins_left(close_time) if close_time else None
    quotes = _quotes(ticker, market)
    yes_bid, yes_ask = quotes["yes_bid"], quotes["yes_ask"]
    no_bid, no_ask = quotes["no_bid"], quotes["no_ask"]
    conn.execute(
        """
        INSERT OR REPLACE INTO live_quotes(
            ticker, ts, mins_left, yes_bid, yes_ask, no_bid, no_ask
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ticker,
            datetime.now(timezone.utc).timestamp(),
            mins,
            yes_bid,
            yes_ask,
            no_bid,
            no_ask,
        ),
    )
    exit_trade = None
    scalp_exits = []
    if mins is None or mins > 0:
        if paper_open:
            exit_trade = maybe_exit_trade(conn, ticker, yes_bid, no_bid)
        scalp_exits = maybe_exit_scalps(conn, ticker, yes_bid, no_bid)
        maybe_reverse_scalps(
            conn,
            ticker,
            yes_bid,
            no_bid,
            yes_ask,
            no_ask,
            _reverse_context(conn, ticker, market, mins),
        )
        # A scalp test can still be open on an earlier window after the paper desk sold.
        for scalp in open_scalp_trades(conn):
            if scalp["ticker"] != ticker:
                _refresh_and_exit_scalp(conn, scalp["ticker"])
    conn.commit()
    broker.watch(conn, ticker, yes_bid, no_bid, mins)
    bid = yes_bid if trade["side"] == "UP" else no_bid
    bid_text = "n/a" if bid is None else f"{bid:.2f}"
    print(
        f"{trade['ticker']}  holding {trade['side']} @ {trade['price']:.2f}  "
        f"bid {bid_text}"
    )
    if exit_trade:
        print(
            f"  paper SELL {exit_trade['side']} @ {exit_trade['exit_price']:.2f}  "
            f"{exit_trade['reason']}  pnl ${exit_trade['pnl']:.2f}"
        )
        print(f"  {exit_trade['detail']}")
    _print_scalp_exits(scalp_exits)
    return exit_trade


def _print_scalp_exits(scalp_exits):
    extra_closed = 0
    for closed in scalp_exits:
        if closed.get("style") == "extra":
            extra_closed += 1
            continue
        kind = "floor" if closed.get("style") == "floor" else f"for ${closed['target']:.0f}"
        print(
            f"  scalp ${closed['budget']:.0f} {kind} "
            f"SELL {closed['side']} @ {closed['exit_price']:.2f}  "
            f"{closed['reason']}  pnl ${closed['pnl']:.2f}"
        )
    if extra_closed:
        print(f"  extra scalps closed: {extra_closed}")


def _refresh_and_exit_scalp(conn, ticker):
    market = None
    if ticker not in _CLOSE_TIMES:
        market = market_by_ticker(ticker)
        if market.get("close_time"):
            _CLOSE_TIMES[ticker] = market["close_time"]
    close_time = _CLOSE_TIMES.get(ticker)
    mins = _mins_left(close_time) if close_time else None
    if mins is not None and mins <= 0:
        return
    quotes = _quotes(ticker, market)
    maybe_exit_scalps(conn, ticker, quotes["yes_bid"], quotes["no_bid"])
    maybe_reverse_scalps(
        conn,
        ticker,
        quotes["yes_bid"],
        quotes["no_bid"],
        quotes["yes_ask"],
        quotes["no_ask"],
        _reverse_context(conn, ticker, market, mins),
    )


def _reverse_context(conn, ticker, market, mins):
    """Live model, chart, and price context for the reverse scalp test."""
    try:
        if market is None:
            market = market_by_ticker(ticker)
        strike = market.get("floor_strike")
        if strike in (None, "") or mins is None:
            return None
        spot = coinbase_spot()
        sigma = coinbase_sigma_per_minute()
        closes = coinbase_closes()
        chart_side = chart_bias(closes, sigma)
        pattern = chart_pattern(closes)
        p_up = apply_trained(conn, predict_up(spot, float(strike), mins, sigma), mins, chart_side)
        return {
            "p_up": p_up,
            "chart_side": chart_side,
            "pattern": pattern,
            "spot": spot,
            "strike": float(strike),
            "mins": mins,
        }
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None


def open_paper_trade(conn, ticker):
    """Return the open paper trade for this window, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts, peak_bid FROM paper_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchone()


def maybe_paper_trade(conn, ticker, signal, p_up, yes_ask, no_ask):
    """Record at most one simulated buy per window, at the first signal."""
    existing = conn.execute(
        "SELECT ticker FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone()
    if existing:
        return None

    price = yes_ask if signal == "UP" else no_ask
    fee = taker_fee(price)
    if fee is None:
        return None
    p_side = p_up if signal == "UP" else (None if p_up is None else 1.0 - p_up)
    conn.execute(
        """
        INSERT INTO paper_trades(ticker, ts, side, price, fee, p_side)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ticker, datetime.now(timezone.utc).timestamp(), signal, price, fee, p_side),
    )
    detail = f"{signal} 1 @ {price:.2f}  fee {fee:.2f}  paid {price + fee:.2f}"
    write_paper_log(conn, ticker, "BUY", detail)
    open_scalp_buys(conn, ticker, signal, price)
    return {"side": signal, "price": price, "fee": fee, "detail": detail}


def maybe_exit_trade(conn, ticker, yes_bid, no_bid):
    """Sell an open paper contract if the bid hits the stop, take profit, or rising floor."""
    trade = conn.execute(
        """
        SELECT side, price, fee, peak_bid FROM paper_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchone()
    if trade is None:
        return None

    bid = yes_bid if trade["side"] == "UP" else no_bid
    if bid is None or not 0 < bid < 1:
        return None

    stop_pct = config.STOP_LOSS_PCT
    take_pct = config.TAKE_PROFIT_PCT
    reason, peak, floor = decide_exit(
        trade["price"],
        bid,
        trade["peak_bid"],
        stop_pct,
        take_pct,
    )
    if peak != trade["peak_bid"]:
        conn.execute(
            "UPDATE paper_trades SET peak_bid = ? WHERE ticker = ?",
            (peak, ticker),
        )
    if reason is None:
        return None

    exit_fee = taker_fee(bid)
    if exit_fee is None:
        return None
    pnl = bid - trade["price"] - trade["fee"] - exit_fee
    stop_price = floor if reason == "RISING FLOOR" else (
        None if stop_pct is None else trade["price"] * (1 - stop_pct / 100)
    )
    take_price = None if take_pct is None else trade["price"] * (1 + take_pct / 100)
    detail = exit_detail(
        trade["price"],
        trade["fee"],
        pnl,
        bid,
        exit_fee,
        reason=reason,
        stop_price=stop_price,
        take_price=take_price,
    )
    conn.execute(
        """
        UPDATE paper_trades
        SET exit_price = ?, exit_fee = ?, exit_reason = ?, exit_ts = ?, pnl = ?
        WHERE ticker = ?
        """,
        (bid, exit_fee, reason, datetime.now(timezone.utc).timestamp(), pnl, ticker),
    )
    write_paper_log(conn, ticker, reason, detail)
    return {
        "side": trade["side"],
        "exit_price": bid,
        "reason": reason,
        "pnl": pnl,
        "detail": detail,
    }


def settle(conn):
    """Fill in official results and score any paper trades for those windows."""
    pending = conn.execute("SELECT ticker FROM results WHERE result IS NULL").fetchall()
    updated = 0
    for row in pending:
        ticker = row["ticker"]
        market = market_by_ticker(ticker)
        result = (market.get("result") or "").lower()
        if result not in ("yes", "no"):
            continue
        expiration = market.get("expiration_value")
        expiration_value = float(expiration) if expiration not in (None, "") else None
        conn.execute(
            """
            UPDATE results
            SET result = ?, expiration_value = ?, settled_ts = ?
            WHERE ticker = ?
            """,
            (result, expiration_value, datetime.now(timezone.utc).timestamp(), ticker),
        )
        settle_paper(conn, ticker, result)
        settle_scalps(conn, ticker, result)
        updated += 1
    broker.settle(conn)
    if updated:
        conn.commit()
    return updated


def settle_paper(conn, ticker, result):
    trade = conn.execute(
        "SELECT side, price, fee FROM paper_trades WHERE ticker = ? AND pnl IS NULL",
        (ticker,),
    ).fetchone()
    if trade is None:
        return None
    won = (trade["side"] == "UP" and result == "yes") or (
        trade["side"] == "DOWN" and result == "no"
    )
    payout = 1.0 if won else 0.0
    pnl = payout - trade["price"] - trade["fee"]
    detail = exit_detail(
        trade["price"],
        trade["fee"],
        pnl,
        payout,
        0,
        reason="SETTLEMENT",
    )
    conn.execute(
        """
        UPDATE paper_trades
        SET result = ?, pnl = ?, exit_reason = 'SETTLEMENT'
        WHERE ticker = ?
        """,
        (result, pnl, ticker),
    )
    write_paper_log(conn, ticker, "SETTLEMENT", detail)
    print(f"  paper SETTLED {trade['side']}  {detail}")
    return pnl
