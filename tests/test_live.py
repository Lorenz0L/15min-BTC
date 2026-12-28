import tempfile
import unittest
from pathlib import Path

from kalshi_btc.collector import maybe_exit_trade, maybe_paper_trade
from kalshi_btc.db import connect
from kalshi_btc.live import latest_live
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
        self.assertEqual(load_exit_settings(self.conn), (15.0, None))

    def test_live_view_hides_the_prediction_while_holding(self):
        self.add_snapshot(1, "DOWN", 0.40)
        maybe_paper_trade(self.conn, "TEST-1", "DOWN", 0.40, 0.50, 0.52)
        self.add_snapshot(2, "UP", 0.62)
        self.conn.commit()
        view = latest_live(self.conn)
        self.assertIsNotNone(view["holding"])
        self.assertEqual(view["holding"]["side"], "DOWN")
        self.assertEqual(view["snapshot"]["signal"], "UP")

    def test_live_view_shows_the_prediction_after_exit(self):
        save_exit_settings(self.conn, 20.0, 20.0)
        self.add_snapshot(1, "UP", 0.60, yes_bid=0.50, no_bid=0.48)
        maybe_paper_trade(self.conn, "TEST-1", "UP", 0.60, 0.50, 0.52)
        maybe_exit_trade(self.conn, "TEST-1", 0.40, 0.60)
        self.add_snapshot(3, "SKIP", 0.51)
        self.conn.commit()
        view = latest_live(self.conn)
        self.assertIsNone(view["holding"])
        self.assertEqual(view["snapshot"]["signal"], "SKIP")
        self.assertEqual(view["closed_trades"], 1)
