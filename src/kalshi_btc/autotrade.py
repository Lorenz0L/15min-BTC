"""Real Kalshi orders for the auto trader, with a demo mode and hard limits.

Orders only go out while the auto trader is switched on. Each order is
immediate-or-cancel at the current top-of-book price, so nothing rests on the
book after the bot stops watching.
"""

import base64
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding

HOSTS = {
    "demo": {
        "read": "https://external-api-read.demo.kalshi.co/trade-api/v2",
        "write": "https://external-api.demo.kalshi.co/trade-api/v2",
    },
    "live": {
        "read": "https://external-api-read.kalshi.com/trade-api/v2",
        "write": "https://external-api.kalshi.com/trade-api/v2",
    },
}

_KEYS = {}


class KalshiError(Exception):
    """Kalshi refused a request, or the reply could not be used."""


def _sign(key, message):
    data = message.encode("utf-8")
    if isinstance(key, ed25519.Ed25519PrivateKey):
        signature = key.sign(data)
    else:
        signature = key.sign(
            data,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
    return base64.b64encode(signature).decode("ascii")


def _load_key(path):
    stamp = Path(path).stat().st_mtime
    cached = _KEYS.get(path)
    if cached is None or cached[0] != stamp:
        key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
        _KEYS[path] = (stamp, key)
    return _KEYS[path][1]


def check_key(env, key_id, key_path):
    """Load the key and read the balance. Returns the balance in dollars."""
    return KalshiAccount(env, key_id, key_path).balance()


def order_body(ticker, action, side, price, count, client_order_id):
    """Translate buy/sell of Up (yes) or Down (no) into Kalshi's yes-only book.

    Buying Down means selling Yes at 1 - price; selling Down means buying Yes
    back at 1 - price.
    """
    yes_price = price if side == "UP" else 1.0 - price
    return {
        "ticker": ticker,
        "client_order_id": client_order_id,
        "side": "bid" if (action == "buy") == (side == "UP") else "ask",
        "count": str(int(count)),
        "price": f"{yes_price:.4f}",
        "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross",
        "reduce_only": action == "sell",
    }


class KalshiAccount:
    def __init__(self, env, key_id, key_path):
        if env not in HOSTS:
            raise KalshiError(f"Unknown environment {env!r}.")
        self.env = env
        self.key_id = key_id
        self.key_path = key_path

    def _request(self, method, path, body=None, params=None):
        url = HOSTS[self.env]["read" if method == "GET" else "write"] + path
        for attempt in range(3):
            stamp = str(int(time.time() * 1000))
            headers = {
                "KALSHI-ACCESS-KEY": self.key_id,
                "KALSHI-ACCESS-TIMESTAMP": stamp,
                "KALSHI-ACCESS-SIGNATURE": _sign(
                    _load_key(self.key_path), stamp + method + urlparse(url).path
                ),
            }
            reply = requests.request(
                method, url, headers=headers, json=body, params=params, timeout=10
            )
            if reply.status_code != 429:
                break
            time.sleep(0.5 * (attempt + 1))
        if reply.status_code not in (200, 201):
            raise KalshiError(f"{method} {path} returned {reply.status_code}: {reply.text[:200]}")
        return reply.json()

    def balance(self):
        return float(self._request("GET", "/portfolio/balance")["balance_dollars"])

    def position(self, ticker):
        """Signed contracts held: positive Yes, negative No, 0 when flat."""
        data = self._request("GET", "/portfolio/positions", params={"ticker": ticker})
        rows = [row for row in data.get("market_positions", []) if row.get("ticker") == ticker]
        return float(rows[0].get("position_fp") or 0) if rows else 0.0

    def result(self, ticker):
        market = self._request("GET", f"/markets/{ticker}").get("market", {})
        result = (market.get("result") or "").lower()
        return result if result in ("yes", "no") else None

    def order(self, ticker, action, side, price, count):
        data = self._request(
            "POST",
            "/portfolio/events/orders",
            body=order_body(ticker, action, side, price, count, uuid.uuid4().hex),
        )
        filled = int(float(data.get("fill_count") or 0))
        yes_price = data.get("average_fill_price")
        fill_price = None
        if yes_price not in (None, ""):
            fill_price = float(yes_price) if side == "UP" else 1.0 - float(yes_price)
        fee = data.get("average_fee_paid")
        return {
            "filled": filled,
            "price": fill_price,
            "fee": None if fee in (None, "") else float(fee),
            "order_id": data.get("order_id"),
        }
