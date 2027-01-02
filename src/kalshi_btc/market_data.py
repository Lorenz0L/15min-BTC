"""Public market data. These reads need no API key and place no orders."""

import math
import statistics
import time
from datetime import datetime, timezone

import requests

from kalshi_btc.config import COINBASE_BASE, KALSHI_BASE, SERIES

CLOSED_STATUSES = {"closed", "settled", "finalized", "determined"}
LIVE_CLOSE_MINUTES = 20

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


def _close_minutes(close_time, now=None):
    if not close_time:
        return None
    close = datetime.fromisoformat(str(close_time).replace("Z", "+00:00"))
    stamp = datetime.now(timezone.utc) if now is None else now
    return (close - stamp).total_seconds() / 60


def market_is_live(market, now=None):
    """True when this market is still inside a tradable 15-minute window."""
    mins = _close_minutes(market.get("close_time"), now)
    if mins is None or mins <= 0 or mins > LIVE_CLOSE_MINUTES:
        return False
    status = (market.get("status") or "").lower()
    return status not in CLOSED_STATUSES


def _live_markets(markets, now=None):
    return [market for market in markets or [] if market_is_live(market, now)]


def open_btc_market():
    """Return the open KXBTC15M market that closes soonest, or None."""
    now = datetime.now(timezone.utc)
    payload = get_json(
        f"{KALSHI_BASE}/markets",
        series_ticker=SERIES,
        status="open",
        limit=20,
    )
    live = _live_markets(payload.get("markets"), now)
    if not live:
        stamp = int(time.time())
        try:
            nearby = get_json(
                f"{KALSHI_BASE}/markets",
                series_ticker=SERIES,
                min_close_ts=stamp - 60,
                max_close_ts=stamp + LIVE_CLOSE_MINUTES * 60,
                limit=20,
            )
        except requests.RequestException:
            nearby = {"markets": []}
        live = _live_markets(nearby.get("markets"), now)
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


def _best_bid_size(levels):
    best_price = None
    best_size = None
    for price, size in levels or []:
        price = float(price)
        size = float(size)
        if size > 0 and (best_price is None or price > best_price):
            best_price = price
            best_size = size
    return best_size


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
        "yes_ask_size": _best_bid_size(book.get("no_dollars")),
        "no_ask_size": _best_bid_size(book.get("yes_dollars")),
    }


def orderbook_quotes(ticker):
    """Live best prices straight from Kalshi's order book."""
    payload = get_json(f"{KALSHI_BASE}/markets/{ticker}/orderbook", depth=1)
    return quotes_from_book(payload["orderbook_fp"])


def coinbase_spot():
    return float(get_json(f"{COINBASE_BASE}/ticker")["price"])


def coinbase_candles(lookback=60, granularity=60):
    """Return OHLC candles, oldest first.

    Coinbase candles are [time, low, high, open, close, volume], newest first.
    """
    candles = get_json(f"{COINBASE_BASE}/candles", granularity=granularity)
    newest_first = candles[:lookback]
    rows = []
    for time_, low, high, open_, close, volume in reversed(newest_first):
        rows.append(
            {
                "time": time_,
                "low": float(low),
                "high": float(high),
                "open": float(open_),
                "close": float(close),
                "volume": float(volume),
            }
        )
    return rows


def coinbase_closes(lookback=60):
    """Return 1-minute closes, oldest first."""
    return [candle["close"] for candle in coinbase_candles(lookback)]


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
