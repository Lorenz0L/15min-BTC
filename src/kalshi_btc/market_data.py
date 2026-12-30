"""Public market data. These reads need no API key and place no orders."""

import math
import statistics

import requests

from kalshi_btc.config import COINBASE_BASE, KALSHI_BASE, SERIES

SESSION = requests.Session()
SESSION.headers.update(
    {"Accept": "application/json", "User-Agent": "kalshi-btc-research/0.1"}
)


def get_json(url, **params):
    response = SESSION.get(url, params=params, timeout=15)
    response.raise_for_status()
    return response.json()


def dollars(value):
    if value in (None, ""):
        return None
    return float(value)


def open_btc_market():
    """Return the open KXBTC15M market that closes soonest, or None."""
    payload = get_json(
        f"{KALSHI_BASE}/markets",
        series_ticker=SERIES,
        status="open",
        limit=20,
    )
    markets = payload.get("markets") or []
    live = [market for market in markets if market.get("close_time")]
    if not live:
        return None
    return min(live, key=lambda market: market["close_time"])


def market_by_ticker(ticker):
    return get_json(f"{KALSHI_BASE}/markets/{ticker}")["market"]


def quotes_from_market(market):
    """Top-of-book prices from the slower market summary."""
    return {
        name: dollars(market.get(f"{name}_dollars"))
        for name in ("yes_bid", "yes_ask", "no_bid", "no_ask")
    }


def _best_bid(levels):
    prices = [float(price) for price, size in (levels or []) if float(size) > 0]
    return max(prices) if prices else None


def quotes_from_book(book):
    """Turn Kalshi's bid-only order book into bids and asks for both sides.

    A No bid at 0.30 is an offer to sell Yes at 0.70, and the reverse.
    An empty side is reported as bid 0.00 and ask 1.00, like the summary does.
    """
    yes_bid = _best_bid(book.get("yes_dollars"))
    no_bid = _best_bid(book.get("no_dollars"))
    return {
        "yes_bid": 0.0 if yes_bid is None else yes_bid,
        "no_bid": 0.0 if no_bid is None else no_bid,
        "yes_ask": 1.0 if no_bid is None else round(1.0 - no_bid, 4),
        "no_ask": 1.0 if yes_bid is None else round(1.0 - yes_bid, 4),
    }


def orderbook_quotes(ticker):
    """Live best prices straight from Kalshi's order book."""
    payload = get_json(f"{KALSHI_BASE}/markets/{ticker}/orderbook", depth=1)
    return quotes_from_book(payload["orderbook_fp"])


def coinbase_spot():
    return float(get_json(f"{COINBASE_BASE}/ticker")["price"])


def coinbase_closes(lookback=60):
    """Return 1-minute closes, oldest first.

    Coinbase candles are [time, low, high, open, close, volume], newest first.
    """
    candles = get_json(f"{COINBASE_BASE}/candles", granularity=60)
    newest_first = [float(row[4]) for row in candles[:lookback]]
    return list(reversed(newest_first))


def coinbase_sigma_per_minute(lookback=60):
    """Sample standard deviation of 1-minute log returns.

    Coinbase candles are [time, low, high, open, close, volume], newest first.
    """
    candles = get_json(f"{COINBASE_BASE}/candles", granularity=60)
    closes = [float(row[4]) for row in candles[: lookback + 1]]
    if len(closes) < 3:
        return None
    returns = [
        math.log(newer / older)
        for newer, older in zip(closes, closes[1:])
        if older > 0
    ]
    if len(returns) < 2:
        return None
    sigma = statistics.stdev(returns)
    return sigma if sigma > 0 else None
