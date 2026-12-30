import tempfile
import unittest
from pathlib import Path

from kalshi_btc import config
from unittest.mock import patch

from kalshi_btc.collector import (
    check_hold,
    maybe_exit_trade,
    maybe_paper_trade,
    open_paper_trade,
    settle_paper,
)
import requests

from kalshi_btc.db import connect
from kalshi_btc.market_data import quotes_from_book
from kalshi_btc.score import brier, window_rows


class PaperTradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "test.db")
        self.old_stop = config.STOP_LOSS_PCT
        self.old_take = config.TAKE_PROFIT_PCT
        config.STOP_LOSS_PCT = 20.0
        config.TAKE_PROFIT_PCT = 20.0
        self.old_floor = config.RISING_FLOOR
        config.RISING_FLOOR = True
        config.FLOOR_GAP = 0.10

    def tearDown(self):
        config.STOP_LOSS_PCT = self.old_stop
        config.TAKE_PROFIT_PCT = self.old_take
        config.RISING_FLOOR = self.old_floor
        self.conn.close()
        self.tmp.cleanup()

    def test_only_one_paper_trade_per_window(self):
        first = maybe_paper_trade(self.conn, "TEST-1", "UP", 0.70, 0.50, 0.52)
        second = maybe_paper_trade(self.conn, "TEST-1", "DOWN", 0.70, 0.50, 0.40)
        self.conn.commit()
        count = self.conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(count, 1)

    def test_winning_up_trade_pays_one_dollar_minus_cost(self):
        maybe_paper_trade(self.conn, "TEST-2", "UP", 0.70, 0.50, 0.52)
        pnl = settle_paper(self.conn, "TEST-2", "yes")
        self.conn.commit()
        # Buy at 0.50, fee rounds to 0.02, win pays 1.00.
        self.assertAlmostEqual(pnl, 0.48)

    def test_losing_trade_loses_price_plus_fee(self):
        maybe_paper_trade(self.conn, "TEST-3", "DOWN", 0.30, 0.62, 0.40)
        pnl = settle_paper(self.conn, "TEST-3", "yes")
        self.conn.commit()
        self.assertAlmostEqual(pnl, -0.42)

    def test_rising_floor_holds_past_take_profit_and_sells_on_a_drop(self):
        maybe_paper_trade(self.conn, "TEST-4", "UP", 0.60, 0.50, 0.52)
        self.assertIsNone(maybe_exit_trade(self.conn, "TEST-4", 0.60, 0.40))
        self.assertIsNone(maybe_exit_trade(self.conn, "TEST-4", 0.72, 0.28))
        peak = self.conn.execute(
            "SELECT peak_bid FROM paper_trades WHERE ticker = 'TEST-4'"
        ).fetchone()["peak_bid"]
        self.assertAlmostEqual(peak, 0.72)
        # Floor is 10 cents under the 0.72 high.
        self.assertIsNone(maybe_exit_trade(self.conn, "TEST-4", 0.63, 0.37))
        closed = maybe_exit_trade(self.conn, "TEST-4", 0.62, 0.38)
        self.assertIsNotNone(closed)
        self.assertEqual(closed["reason"], "RISING FLOOR")
        self.conn.commit()
        row = self.conn.execute(
            "SELECT pnl, exit_reason FROM paper_trades WHERE ticker = 'TEST-4'"
        ).fetchone()
        self.assertEqual(row["exit_reason"], "RISING FLOOR")
        self.assertGreater(row["pnl"], 0)

    def test_hold_check_sells_when_the_bid_hits_the_stop(self):
        maybe_paper_trade(self.conn, "TEST-HOLD", "UP", 0.60, 0.50, 0.52)
        self.conn.execute(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side
            ) VALUES (1, 'TEST-HOLD', 100, 100, 8, 0.1, 0.50, 0.52, 0.48, 0.50, 0.60, 'UP', NULL, 'FLAT')
            """
        )
        self.conn.commit()
        # The slower summary still shows 0.50; the live order book shows 0.40.
        market = {
            "yes_bid_dollars": "0.50",
            "no_bid_dollars": "0.48",
            "yes_ask_dollars": "0.52",
            "no_ask_dollars": "0.50",
            "close_time": "2099-01-01T00:00:00Z",
        }
        book = {"orderbook_fp": {
            "yes_dollars": [["0.4000", "100.00"]],
            "no_dollars": [["0.5800", "100.00"]],
        }}
        with patch("kalshi_btc.collector.market_by_ticker", return_value=market), patch(
            "kalshi_btc.market_data.get_json", return_value=book
        ):
            closed = check_hold(self.conn)
        self.assertIsNotNone(closed)
        self.assertEqual(closed["reason"], "STOP LOSS")
        self.assertEqual(closed["exit_price"], 0.40)
        row = self.conn.execute(
            "SELECT yes_bid, mins_left FROM snapshots WHERE ticker = 'TEST-HOLD'"
        ).fetchone()
        self.assertEqual((row["yes_bid"], row["mins_left"]), (0.50, 8))

    def test_hold_check_falls_back_when_the_order_book_fails(self):
        maybe_paper_trade(self.conn, "TEST-FALLBACK", "UP", 0.60, 0.50, 0.52)
        market = {"yes_bid_dollars": "0.65", "close_time": "2099-01-01T00:00:00Z"}
        with patch("kalshi_btc.collector.market_by_ticker", return_value=market), patch(
            "kalshi_btc.market_data.get_json", side_effect=requests.ConnectionError("down")
        ):
            closed = check_hold(self.conn)
        self.assertIsNone(closed)
        peak = self.conn.execute(
            "SELECT peak_bid FROM paper_trades WHERE ticker = 'TEST-FALLBACK'"
        ).fetchone()["peak_bid"]
        self.assertAlmostEqual(peak, 0.65)

    def test_order_book_bids_become_both_sides(self):
        quotes = quotes_from_book({
            "yes_dollars": [["0.2900", "5.00"], ["0.3000", "5.00"]],
            "no_dollars": [["0.6900", "5.00"]],
        })
        self.assertEqual(
            quotes, {"yes_bid": 0.30, "yes_ask": 0.31, "no_bid": 0.69, "no_ask": 0.70}
        )
        empty = quotes_from_book({"yes_dollars": [], "no_dollars": [["0.9990", "5"]]})
        self.assertEqual((empty["yes_bid"], empty["yes_ask"], empty["no_ask"]), (0.0, 0.001, 1.0))

    def test_stop_loss_sells_when_bid_falls(self):
        maybe_paper_trade(self.conn, "TEST-5", "UP", 0.60, 0.50, 0.52)
        closed = maybe_exit_trade(self.conn, "TEST-5", 0.40, 0.60)
        self.assertIsNotNone(closed)
        self.assertEqual(closed["reason"], "STOP LOSS")
        self.assertLess(closed["pnl"], 0)
        self.assertIn("price -20%", closed["detail"])
        self.assertIn("money ", closed["detail"])
        self.assertIn("fees ", closed["detail"])
        logged = self.conn.execute(
            "SELECT event, detail FROM paper_log WHERE ticker = 'TEST-5' ORDER BY id"
        ).fetchall()
        self.assertEqual([row["event"] for row in logged], ["BUY", "STOP LOSS"])

    def test_open_trade_hides_later_predictions_until_exit(self):
        maybe_paper_trade(self.conn, "TEST-6", "DOWN", 0.35, 0.62, 0.40)
        self.conn.commit()
        self.assertIsNotNone(open_paper_trade(self.conn, "TEST-6"))
        config.RISING_FLOOR = False
        maybe_exit_trade(self.conn, "TEST-6", 0.60, 0.32)
        config.RISING_FLOOR = True
        self.conn.commit()
        self.assertIsNone(open_paper_trade(self.conn, "TEST-6"))


class ScoreTests(unittest.TestCase):
    def test_brier_is_zero_for_perfect_probabilities(self):
        self.assertEqual(brier([(1.0, 1.0), (0.0, 0.0)]), 0.0)

    def test_window_score_uses_snapshot_closest_to_eight_minutes(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "score.db")
        conn.execute(
            "INSERT INTO results(ticker, result, rules) VALUES ('W1', 'yes', 'rules')"
        )
        conn.executemany(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge
            ) VALUES (?, 'W1', 1, 1, ?, 0.1, 0.4, 0.5, 0.5, 0.6, ?, 'SKIP', NULL)
            """,
            [(1, 12.0, 0.55), (2, 8.2, 0.61), (3, 2.0, 0.90)],
        )
        conn.commit()
        rows = window_rows(conn)
        conn.close()
        tmp.cleanup()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["mins_left"], 8.2)
        self.assertAlmostEqual(rows[0]["p_up"], 0.61)


if __name__ == "__main__":
    unittest.main()
