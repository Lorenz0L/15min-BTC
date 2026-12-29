"""Scan the open BTC 15-minute market, log a snapshot, and maybe paper trade.

This module never sends an order to Kalshi.
"""

from datetime import datetime, timezone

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
    dollars,
    market_by_ticker,
    open_btc_market,
)
from kalshi_btc.predictor import choose_signal, predict_up
from kalshi_btc.settings import apply_exit_settings
from kalshi_btc.train import apply_trained


def _mins_left(close_time):
    close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    return (close - datetime.now(timezone.utc)).total_seconds() / 60


def scan_once(conn):
    apply_exit_settings(conn)
    market = open_btc_market()
    if market is None:
        print("No open KXBTC15M market")
        return None

    ticker = market["ticker"]
    mins = _mins_left(market["close_time"])
    strike = market.get("floor_strike")
    yes_ask = dollars(market.get("yes_ask_dollars"))
    no_ask = dollars(market.get("no_ask_dollars"))
    yes_bid = dollars(market.get("yes_bid_dollars"))
    no_bid = dollars(market.get("no_bid_dollars"))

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

    exit_trade = maybe_exit_trade(conn, ticker, yes_bid, no_bid)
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
    return {"ticker": ticker, "signal": signal, "p_up": p_up}


def open_any_paper_trade(conn):
    """Return the open paper trade, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts FROM paper_trades
        WHERE pnl IS NULL
        ORDER BY ts DESC
        LIMIT 1
        """
    ).fetchone()


def check_hold(conn):
    """Refresh the held contract price and sell if stop or take profit hits."""
    apply_exit_settings(conn)
    trade = open_any_paper_trade(conn)
    if trade is None:
        return None

    market = market_by_ticker(trade["ticker"])
    yes_bid = dollars(market.get("yes_bid_dollars"))
    no_bid = dollars(market.get("no_bid_dollars"))
    yes_ask = dollars(market.get("yes_ask_dollars"))
    no_ask = dollars(market.get("no_ask_dollars"))
    mins = _mins_left(market["close_time"]) if market.get("close_time") else None
    conn.execute(
        """
        UPDATE snapshots
        SET yes_bid = ?, no_bid = ?, yes_ask = ?, no_ask = ?,
            mins_left = COALESCE(?, mins_left)
        WHERE id = (
            SELECT id FROM snapshots WHERE ticker = ? ORDER BY id DESC LIMIT 1
        )
        """,
        (yes_bid, no_bid, yes_ask, no_ask, mins, trade["ticker"]),
    )
    exit_trade = maybe_exit_trade(conn, trade["ticker"], yes_bid, no_bid)
    conn.commit()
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
    return exit_trade


def open_paper_trade(conn, ticker):
    """Return the open paper trade for this window, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts FROM paper_trades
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
    return {"side": signal, "price": price, "fee": fee}


def maybe_exit_trade(conn, ticker, yes_bid, no_bid):
    """Sell an open paper contract if the bid hits stop loss or take profit."""
    trade = conn.execute(
        """
        SELECT side, price, fee FROM paper_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchone()
    if trade is None:
        return None

    bid = yes_bid if trade["side"] == "UP" else no_bid
    if bid is None or not 0 < bid < 1:
        return None

    reason = None
    stop_pct = config.STOP_LOSS_PCT
    take_pct = config.TAKE_PROFIT_PCT
    if stop_pct is not None and bid <= trade["price"] * (1 - stop_pct / 100):
        reason = "STOP LOSS"
    elif take_pct is not None and bid >= trade["price"] * (1 + take_pct / 100):
        reason = "TAKE PROFIT"
    if reason is None:
        return None

    exit_fee = taker_fee(bid)
    if exit_fee is None:
        return None
    pnl = bid - trade["price"] - trade["fee"] - exit_fee
    conn.execute(
        """
        UPDATE paper_trades
        SET exit_price = ?, exit_fee = ?, exit_reason = ?, exit_ts = ?, pnl = ?
        WHERE ticker = ?
        """,
        (bid, exit_fee, reason, datetime.now(timezone.utc).timestamp(), pnl, ticker),
    )
    return {
        "side": trade["side"],
        "exit_price": bid,
        "reason": reason,
        "pnl": pnl,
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
        updated += 1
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
    conn.execute(
        """
        UPDATE paper_trades
        SET result = ?, pnl = ?, exit_reason = 'SETTLEMENT'
        WHERE ticker = ?
        """,
        (result, pnl, ticker),
    )
    return pnl
