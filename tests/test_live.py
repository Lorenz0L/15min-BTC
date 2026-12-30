import tempfile
import time
import unittest
from pathlib import Path

from kalshi_btc.collector import maybe_exit_trade, maybe_paper_trade
from kalshi_btc.db import connect
from kalshi_btc.live import describe_action, latest_live
from kalshi_btc.settings import load_exit_settings, save_exit_settings


class LiveViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add_snapshot(self, ts, signal, p_up, yes_bid=0.48, no_bid=0.50):
        self.conn.execute(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side
            ) VALUES (?, 'TEST-1', 100, 100, 8, 0.1, ?, 0.50, ?, 0.52, ?, ?, NULL, 'FLAT')
            """,
            (ts, yes_bid, no_bid, p_up, signal),
        )
        self.conn.commit()

    def test_saved_percents_round_trip(self):
        save_exit_settings(self.conn, 15.0, None)
        self.assertEqual(load_exit_settings(self.conn)[:2], (15.0, None))

    def test_live_view_shows_the_buy_call_on_the_buy_scan(self):
        now = time.time()
        self.add_snapshot(now, "DOWN", 0.40)
        maybe_paper_trade(self.conn, "TEST-1", "DOWN", 0.40, 0.50, 0.52)
        self.conn.commit()
        view = latest_live(self.conn)
        self.assertTrue(view["locked"])
        self.assertIsNotNone(view["holding"])
        self.assertEqual(view["action"]["label"], "HOLD")

    def test_live_view_hides_the_prediction_while_holding(self):
        now = time.time()
        self.add_snapshot(now, "DOWN", 0.40)
        maybe_paper_trade(self.conn, "TEST-1", "DOWN", 0.40, 0.50, 0.52)
        self.add_snapshot(now + 1, "UP", 0.62)
        self.conn.commit()
        view = latest_live(self.conn)
        self.assertTrue(view["locked"])
        self.assertIsNotNone(view["holding"])
        self.assertEqual(view["holding"]["side"], "DOWN")
        self.assertEqual(view["action"]["label"], "HOLD")
        self.assertEqual(view["snapshot"]["signal"], "UP")

    def test_hold_view_uses_kalshi_live_odds(self):
        now = time.time()
        self.add_snapshot(now, "UP", 0.60, yes_bid=0.48)
        maybe_paper_trade(self.conn, "TEST-1", "UP", 0.60, 0.50, 0.52)
        self.conn.execute(
            "INSERT INTO live_quotes VALUES ('TEST-1', ?, 5.0, 0.54, 0.56, 0.44, 0.46)",
            (now + 1,),
        )
        view = latest_live(self.conn)
        self.assertEqual(view["holding"]["bid"], 0.54)
        self.assertAlmostEqual(view["holding"]["kalshi_up"], 0.55)
        self.assertEqual(view["snapshot"]["mins_left"], 5.0)

    def test_live_view_stays_locked_after_exit_until_the_window_ends(self):
        save_exit_settings(self.conn, 20.0, 20.0)
        now = time.time()
        self.add_snapshot(now, "UP", 0.60, yes_bid=0.50, no_bid=0.48)
        maybe_paper_trade(self.conn, "TEST-1", "UP", 0.60, 0.50, 0.52)
        maybe_exit_trade(self.conn, "TEST-1", 0.40, 0.60)
        self.add_snapshot(now + 2, "DOWN", 0.40)
        self.conn.commit()
        view = latest_live(self.conn)
        self.assertIsNone(view["holding"])
        self.assertTrue(view["locked"])
        self.assertEqual(view["action"]["label"], "SOLD")
        self.assertEqual(view["snapshot"]["signal"], "DOWN")
        self.assertEqual(view["closed_trades"], 1)

    def test_action_says_buy_down_inside_the_band(self):
        action = describe_action(
            {
                "snapshot": {
                    "mins_left": 8,
                    "p_up": 0.40,
                    "chart_side": "FLAT",
                    "spot": 100,
                    "strike": 100,
                },
                "holding": None,
            }
        )
        self.assertEqual(action["label"], "BUY DOWN")

    def test_action_holds_without_showing_a_new_buy(self):
        action = describe_action(
            {
                "snapshot": {"mins_left": 8, "p_up": 0.80, "chart_side": "UP", "spot": 101, "strike": 100},
                "holding": {"side": "DOWN", "price": 0.60, "bid": 0.55, "stop_price": 0.48, "take_price": 0.72},
            }
        )
        self.assertEqual(action["label"], "HOLD")
        self.assertNotIn("BUY", action["label"])
        self.assertNotIn("Model", action["seeing"])

    def test_action_buys_high_down_when_chart_agrees(self):
        action = describe_action(
            {
                "snapshot": {
                    "mins_left": 8,
                    "p_up": 0.15,
                    "chart_side": "DOWN",
                    "pattern": "FLAT",
                    "spot": 90,
                    "strike": 100,
                },
                "holding": None,
            }
        )
        self.assertEqual(action["label"], "BUY DOWN")
        self.assertIn("69%", action["thinking"])

    def test_action_skips_high_up_when_pattern_fights(self):
        action = describe_action(
            {
                "snapshot": {
                    "mins_left": 8,
                    "p_up": 0.80,
                    "chart_side": "FLAT",
                    "pattern": "DOWN",
                    "spot": 101,
                    "strike": 100,
                },
                "holding": None,
            }
        )
        self.assertEqual(action["label"], "DO NOT BUY")
        self.assertIn("69%", action["thinking"])

    def test_live_view_reports_the_next_scan(self):
        self.add_snapshot(1, "SKIP", 0.20)
        view = latest_live(self.conn)
        self.assertIsNotNone(view["seconds_to_scan"])
        self.assertEqual(view["action"]["headline"], "No paper buy on this scan")
