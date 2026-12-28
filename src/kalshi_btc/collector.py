"""Scan the open BTC 15-minute market, log a snapshot, and maybe paper trade.

This module never sends an order to Kalshi.
"""

from datetime import datetime, timezone

from kalshi_btc.config import MAX_MINUTES_LEFT, MIN_EDGE, MIN_MINUTES_LEFT
from kalshi_btc.fees import taker_fee
from kalshi_btc.market_data import (
    coinbase_sigma_per_minute,
    coinbase_spot,
    dollars,
    market_by_ticker,
    open_btc_market,
)
from kalshi_btc.predictor import choose_signal, predict_up


def _mins_left(close_time):
    close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    return (close - datetime.now(timezone.utc)).total_seconds() / 60


def scan_once(conn):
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
    p_up = predict_up(spot, strike, mins, sigma)

    tradable = MIN_MINUTES_LEFT <= mins <= MAX_MINUTES_LEFT
    if tradable:
        signal, edge = choose_signal(p_up, yes_ask, no_ask, taker_fee, MIN_EDGE)
    else:
        signal, edge = "SKIP", None

    conn.execute(
        """
        INSERT INTO snapshots(
            ts, ticker, spot, strike, mins_left, sigma,
            yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        ),
    )

    paper = None
    if signal in ("UP", "DOWN"):
        paper = maybe_paper_trade(conn, ticker, signal, p_up, yes_ask, no_ask)

    conn.commit()

    p_text = "n/a" if p_up is None else f"{p_up:.0%}"
    yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
    print(
        f"{ticker}  {mins:4.1f}m left  "
        f"BTC {spot:,.2f} vs {strike:,.2f}  "
        f"model Up {p_text}  Up ask {yes_text}  -> {signal}"
    )
    if paper:
        print(f"  paper {paper['side']} 1 @ {paper['price']:.2f}  fee {paper['fee']:.2f}")
    return {"ticker": ticker, "signal": signal, "p_up": p_up}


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
        "SELECT side, price, fee FROM paper_trades WHERE ticker = ? AND result IS NULL",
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
        "UPDATE paper_trades SET result = ?, pnl = ? WHERE ticker = ?",
        (result, pnl, ticker),
    )
    return pnl
