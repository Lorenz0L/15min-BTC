import tempfile
import unittest
from pathlib import Path

from kalshi_btc.db import connect
from kalshi_btc.learn import collect_votes, review_closed, review_votes, time_margin, vote_allows


class LearnTests(unittest.TestCase):
    def test_agree2_needs_two_matching_votes(self):
        votes = collect_votes(0.70, "UP", "FLAT", "UP", "DOWN")
        self.assertTrue(vote_allows("UP", votes, "agree2"))
        self.assertFalse(vote_allows("DOWN", votes, "agree2"))

    def test_early_window_can_require_a_larger_edge(self):
        self.assertEqual(time_margin(13.0, "flat"), 0.05)
        self.assertEqual(time_margin(13.0, "early8"), 0.08)
        self.assertEqual(time_margin(8.0, "early8"), 0.05)

    def test_price_rule_does_not_need_votes(self):
        votes = collect_votes(0.40, "DOWN", "DOWN", "DOWN", "DOWN")
        self.assertTrue(vote_allows("UP", votes, "price"))

    def test_closed_trade_gets_a_reason(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "learn.db")
        conn.execute("INSERT INTO results(ticker, result, rules) VALUES ('W1', 'yes', '')")
        conn.execute(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side, pattern
            ) VALUES (1, 'W1', 100100, 100000, 8, 0.1, 0.49, 0.50, 0.50, 0.51, 0.62, 'UP', 0.1, 'UP', 'UP')
            """
        )
        conn.execute(
            """
            INSERT INTO paper_trades(ticker, ts, side, price, fee, p_side, pnl, exit_reason, result)
            VALUES ('W1', 2, 'UP', 0.50, 0.02, 0.62, 0.46, 'SETTLEMENT', 'yes')
            """
        )
        conn.commit()
        self.assertEqual(review_closed(conn), 1)
        report = review_votes(conn)
        why = conn.execute("SELECT why FROM trade_reviews WHERE ticker = 'W1'").fetchone()["why"]
        conn.close()
        tmp.cleanup()
        self.assertIn("made money", why)
        self.assertIn("candles", why)
        self.assertIn("BTC above the target", why)
        self.assertEqual(report["rule"], "price")


if __name__ == "__main__":
    unittest.main()
