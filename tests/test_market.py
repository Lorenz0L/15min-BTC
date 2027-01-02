import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import requests

from kalshi_btc.market_data import market_is_live, open_btc_market


def _market(ticker, status, minutes, strike=100000):
    close = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return {
        "ticker": ticker,
        "status": status,
        "close_time": close.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "floor_strike": strike,
    }


class OpenMarketTests(unittest.TestCase):
    def test_closed_market_is_not_live(self):
        self.assertFalse(market_is_live(_market("OLD", "closed", -5)))
        self.assertFalse(market_is_live(_market("DONE", "closed", 4)))
        self.assertTrue(market_is_live(_market("LIVE", "active", 8)))

    def test_open_lookup_skips_a_closed_window(self):
        closed = _market("KXBTC15M-CLOSED", "closed", -12)
        live = _market("KXBTC15M-LIVE", "active", 9)

        def fake_get(url, **params):
            if params.get("status") == "open":
                return {"markets": [closed]}
            return {"markets": [closed, live]}

        with patch("kalshi_btc.market_data.get_json", side_effect=fake_get):
            chosen = open_btc_market()
        self.assertEqual(chosen["ticker"], "KXBTC15M-LIVE")

    def test_open_lookup_returns_none_when_nothing_is_live(self):
        closed = _market("KXBTC15M-CLOSED", "closed", -20)
        far = _market("KXBTC15M-FAR", "initialized", 60 * 24 * 30)

        def fake_get(url, **params):
            return {"markets": [closed, far]}

        with patch("kalshi_btc.market_data.get_json", side_effect=fake_get):
            self.assertIsNone(open_btc_market())

    def test_open_lookup_survives_a_failed_nearby_search(self):
        closed = _market("KXBTC15M-CLOSED", "closed", -20)

        def fake_get(url, **params):
            if params.get("status") == "open":
                return {"markets": [closed]}
            raise requests.ConnectionError("down")

        with patch("kalshi_btc.market_data.get_json", side_effect=fake_get):
            self.assertIsNone(open_btc_market())


if __name__ == "__main__":
    unittest.main()
