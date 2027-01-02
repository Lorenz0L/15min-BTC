import tempfile
import unittest
from pathlib import Path

from kalshi_btc.db import connect
from kalshi_btc.gates import priced_signal, safe_signal, safety_gates, side_edge, skip_reason
from kalshi_btc.review import review_rules


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "gates.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_edge_subtracts_ask_and_fee(self):
        self.assertAlmostEqual(side_edge(0.62, 0.50), 0.10)

    def test_price_test_skips_a_favorite_bought_too_rich(self):
        side, edge = priced_signal(0.70, 0.72, 0.30)
        self.assertEqual(side, "SKIP")
        self.assertLess(edge, 0)

    def test_price_test_still_buys_a_cheap_underdog(self):
        side, edge = priced_signal(0.37, 0.30, 0.71)
        self.assertEqual(side, "UP")
        self.assertGreaterEqual(edge, 0.05)

    def test_safe_buy_needs_high_chance_side_and_late_window(self):
        side, _edge = safe_signal(0.92, 0.80, 0.22, 100_400, 100_000, 6)
        self.assertEqual(side, "UP")
        early, _edge = safe_signal(0.92, 0.80, 0.22, 100_400, 100_000, 10)
        self.assertEqual(early, "SKIP")
        wrong_side, _edge = safe_signal(0.92, 0.80, 0.22, 99_900, 100_000, 6)
        self.assertEqual(wrong_side, "SKIP")

    def test_late_skip_does_not_call_a_ninety_percent_bar_early(self):
        reason = skip_reason(
            0.11, 0.08, 0.92, 99_600, 100_000, 5.5, min_chance=0.90, max_mins=14
        )
        self.assertEqual(reason, "chance is not high enough")

    def test_early_buy_needs_ninety_five_percent(self):
        from kalshi_btc.shadow import scan_limits

        chance, max_mins = scan_limits("early95", 12)
        early_low, _edge = safe_signal(
            0.92, 0.80, 0.22, 100_400, 100_000, 12, min_chance=chance, max_mins=max_mins
        )
        self.assertEqual(early_low, "SKIP")
        chance, max_mins = scan_limits("early95", 12)
        early_high, _edge = safe_signal(
            0.97, 0.88, 0.14, 100_400, 100_000, 12, min_chance=chance, max_mins=max_mins
        )
        self.assertEqual(early_high, "UP")

    def test_late_buy_can_take_eighty_percent_when_the_price_pays(self):
        from kalshi_btc.shadow import scan_limits

        chance, max_mins = scan_limits("late80", 6)
        late, _edge = safe_signal(
            0.82, 0.70, 0.32, 100_400, 100_000, 6, min_chance=chance, max_mins=max_mins
        )
        self.assertEqual(late, "UP")
        early_chance, early_max = scan_limits("late80", 12)
        early, _edge = safe_signal(
            0.82, 0.70, 0.32, 100_400, 100_000, 12, min_chance=early_chance, max_mins=early_max
        )
        self.assertEqual(early, "SKIP")

    def test_ask_cap_buys_eighty_percent_when_the_ask_is_not_rich(self):
        side, _edge = safe_signal(
            0.82,
            0.80,
            0.22,
            100_400,
            100_000,
            12,
            min_chance=0.80,
            max_mins=14,
            max_ask=0.88,
            require_edge=False,
        )
        self.assertEqual(side, "UP")
        rich, _edge = safe_signal(
            0.82,
            0.90,
            0.12,
            100_400,
            100_000,
            6,
            min_chance=0.80,
            max_mins=14,
            max_ask=0.88,
            require_edge=False,
        )
        self.assertEqual(rich, "SKIP")

    def test_wide_spread_fails_the_safety_gate(self):
        gates = safety_gates(
            self.conn,
            {
                "yes_bid": 0.40,
                "yes_ask": 0.50,
                "no_bid": 0.50,
                "no_ask": 0.60,
                "yes_ask_size": 5,
                "no_ask_size": 5,
            },
            100_000,
            100_000,
            0.62,
            8,
        )
        self.assertFalse(gates["spread"])
        self.assertFalse(gates["ok"])

    def test_complete_quotes_pass_the_safety_gate(self):
        gates = safety_gates(
            self.conn,
            {
                "yes_bid": 0.49,
                "yes_ask": 0.50,
                "no_bid": 0.50,
                "no_ask": 0.51,
                "yes_ask_size": 5,
                "no_ask_size": 5,
            },
            100_000,
            100_000,
            0.62,
            8,
        )
        self.assertTrue(gates["ok"])


class ReviewTests(unittest.TestCase):
    def test_review_scores_one_snapshot_per_window(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "review.db")
        conn.execute("INSERT INTO results(ticker, result, rules) VALUES ('W1', 'yes', '')")
        conn.execute(
            """
            INSERT INTO snapshots(
                ts, ticker, spot, strike, mins_left, sigma,
                yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side, pattern
            ) VALUES (1, 'W1', 100100, 100000, 8, 0.1, 0.49, 0.50, 0.50, 0.51, 0.62, 'UP', 0.1, 'UP', 'UP')
            """
        )
        conn.commit()
        report = review_rules(conn)
        conn.close()
        tmp.cleanup()
        self.assertEqual(report["windows"], 1)
        self.assertEqual(report["v3"]["trades"], 1)
        self.assertGreater(report["v3"]["pnl"], 0)
        self.assertEqual(report["safe"]["trades"], 0)


if __name__ == "__main__":
    unittest.main()
