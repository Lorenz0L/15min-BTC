import tempfile
import unittest
from pathlib import Path

from kalshi_btc.db import connect
from kalshi_btc.train import (
    apply_weights,
    fit,
    maybe_retrain,
    retrain,
    save_model,
    training_rows,
    walk_forward,
)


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

    def test_retrain_catches_up_when_settled_windows_were_missed(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "catchup.db")
        conn.execute(
            "INSERT INTO results(ticker, result, rules, settled_ts) VALUES ('W1', 'yes', '', 1)"
        )
        conn.execute(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side, pattern
            ) VALUES (1, 'W1', 100100, 100000, 8, 0.1, 0.49, 0.50, 0.50, 0.51, 0.62, 'UP', 0.1, 'UP', 'UP')
            """
        )
        save_model(conn, {"active": False, "windows": 0, "reason": "stale"})
        report = maybe_retrain(conn, 0)
        conn.close()
        try:
            tmp.cleanup()
        except PermissionError:
            pass
        self.assertIsNotNone(report)
        self.assertEqual(report["windows"], 1)

    def test_training_starts_from_the_raw_formula_not_the_stored_correction(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "raw.db")
        conn.execute(
            "INSERT INTO results(ticker, result, rules, settled_ts) VALUES ('W1', 'yes', '', 1)"
        )
        conn.execute(
            """
            INSERT INTO snapshots(ts, ticker, spot, strike, mins_left, sigma, p_up)
            VALUES (1, 'W1', 100000, 100000, 8, 0.001, 0.62)
            """
        )
        rows = training_rows(conn)
        conn.close()
        try:
            tmp.cleanup()
        except PermissionError:
            pass
        self.assertAlmostEqual(rows[0]["p_up"], 0.50)
