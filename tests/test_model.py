import math
import unittest

from kalshi_btc.fees import taker_fee
from kalshi_btc.predictor import choose_signal, predict_up


class PredictorTests(unittest.TestCase):
    def test_at_the_money_is_about_half(self):
        probability = predict_up(100_000, 100_000, 8, 0.001)
        self.assertAlmostEqual(probability, 0.5, places=6)

    def test_above_target_is_more_likely_up(self):
        probability = predict_up(100_500, 100_000, 8, 0.001)
        self.assertGreater(probability, 0.5)

    def test_more_time_pulls_toward_half(self):
        near = predict_up(100_400, 100_000, 2, 0.001)
        far = predict_up(100_400, 100_000, 12, 0.001)
        self.assertGreater(near, far)
        self.assertGreater(far, 0.5)

    def test_bad_inputs_return_none(self):
        self.assertIsNone(predict_up(100_000, 100_000, 0, 0.001))
        self.assertIsNone(predict_up(100_000, 0, 5, 0.001))


class FeeTests(unittest.TestCase):
    def test_one_contract_at_fifty_cents_rounds_up_to_two_cents(self):
        self.assertEqual(taker_fee(0.50), 0.02)

    def test_fee_is_smaller_near_the_edges_before_rounding(self):
        raw_mid = 0.07 * 0.5 * 0.5
        raw_edge = 0.07 * 0.1 * 0.9
        self.assertGreater(raw_mid, raw_edge)
        self.assertEqual(taker_fee(0.10), 0.01)


class SignalTests(unittest.TestCase):
    def test_skip_when_edge_is_too_small(self):
        side, edge = choose_signal(0.52, 0.50, 0.50, taker_fee, 0.05)
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_up_when_model_clears_price_fee_and_margin(self):
        side, edge = choose_signal(0.70, 0.50, 0.52, taker_fee, 0.05)
        self.assertEqual(side, "UP")
        self.assertGreater(edge, 0.05)

    def test_probability_formula_matches_normal_cdf_direction(self):
        # A one-sigma move up should be clearly above 50%, not a coin flip.
        sigma = 0.002
        spot = 100_000 * math.exp(sigma * math.sqrt(8))
        probability = predict_up(spot, 100_000, 8.5, sigma)
        self.assertGreater(probability, 0.8)


if __name__ == "__main__":
    unittest.main()
