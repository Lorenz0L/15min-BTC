import tempfile
import unittest
from pathlib import Path

from kalshi_btc.db import connect
from kalshi_btc.train import apply_weights, fit, retrain, walk_forward


class TrainTests(unittest.TestCase):
    def row(self, ticker, p_up, result, chart_side="FLAT"):
        return {
            "ticker": ticker,
            "p_up": p_up,
            "mins_left": 8.0,
            "chart_side": chart_side,
            "result": result,
        }

    def test_fit_moves_probability_toward_the_settled_side(self):
        rows = [self.row(f"Y{i}", 0.40, "yes") for i in range(20)]
        weights = fit(rows)
        self.assertGreater(apply_weights(weights, 0.40, 8.0, "FLAT"), 0.40)

    def test_retrain_stays_on_baseline_until_enough_windows(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "train.db")
        report = retrain(conn)
        conn.close()
        tmp.cleanup()
        self.assertFalse(report["active"])
        self.assertIn("collecting", report["reason"])

    def test_walk_forward_needs_later_windows(self):
        rows = [self.row(f"W{i}", 0.55, "yes") for i in range(6)]
        self.assertIsNone(walk_forward(rows, holdout=8))
