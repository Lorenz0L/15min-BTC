import math
import unittest

from kalshi_btc.chart import chart_bias, chart_pattern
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
    def test_skip_when_neither_side_is_in_the_band(self):
        side, edge = choose_signal(0.52)
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_up_when_model_is_inside_the_band(self):
        side, edge = choose_signal(0.62)
        self.assertEqual(side, "UP")
        self.assertAlmostEqual(edge, 0.62)

    def test_skip_long_shot_without_chart_support(self):
        side, edge = choose_signal(0.16, chart_side="FLAT", spot=99_000, strike=100_000)
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_skip_when_favorite_is_above_the_band(self):
        side, edge = choose_signal(0.80)
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_high_up_buys_when_chart_agrees(self):
        side, edge = choose_signal(
            0.80, chart_side="UP", pattern="FLAT", spot=100_400, strike=100_000
        )
        self.assertEqual(side, "UP")
        self.assertAlmostEqual(edge, 0.80)

    def test_high_up_buys_when_pattern_agrees(self):
        side, edge = choose_signal(
            0.80, chart_side="FLAT", pattern="UP", spot=100_400, strike=100_000
        )
        self.assertEqual(side, "UP")
        self.assertAlmostEqual(edge, 0.80)

    def test_high_up_skips_when_pattern_fights(self):
        side, edge = choose_signal(
            0.80, chart_side="FLAT", pattern="DOWN", spot=100_400, strike=100_000
        )
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_high_down_buys_when_pattern_agrees(self):
        side, edge = choose_signal(
            0.18, chart_side="FLAT", pattern="DOWN", spot=99_600, strike=100_000
        )
        self.assertEqual(side, "DOWN")
        self.assertAlmostEqual(edge, 0.82)

    def test_down_when_model_down_chance_is_inside_the_band(self):
        side, edge = choose_signal(0.44)
        self.assertEqual(side, "DOWN")
        self.assertAlmostEqual(edge, 0.56)

    def test_long_shot_needs_chart_support(self):
        side, edge = choose_signal(
            0.16, chart_side="FLAT", spot=99_000, strike=100_000
        )
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_chart_alone_does_not_buy_against_the_model(self):
        # BTC above the target with a falling chart used to trigger a reverse
        # Down buy even though the model gave Down only 28%.
        side, edge = choose_signal(
            0.72, chart_side="DOWN", pattern="DOWN", spot=100_060, strike=100_000
        )
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)
        side, edge = choose_signal(
            0.16, chart_side="UP", pattern="UP", spot=99_000, strike=100_000
        )
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)


class ChartTests(unittest.TestCase):
    def test_rising_closes_are_read_as_up(self):
        closes = [100_000 + i * 40 for i in range(16)]
        self.assertEqual(chart_bias(closes, 0.0004), "UP")

    def test_flat_closes_are_read_as_flat(self):
        closes = [100_000] * 16
        self.assertEqual(chart_bias(closes, 0.0004), "FLAT")

    def test_rising_closes_are_an_up_pattern(self):
        closes = [100_000, 100_010, 100_020, 100_030, 100_040, 100_050, 100_060, 100_070]
        self.assertEqual(chart_pattern(closes), "UP")

    def test_falling_closes_are_a_down_pattern(self):
        closes = [100_070, 100_060, 100_050, 100_040, 100_030, 100_020, 100_010, 100_000]
        self.assertEqual(chart_pattern(closes), "DOWN")

    def test_probability_formula_matches_normal_cdf_direction(self):
        # A one-sigma move up should be clearly above 50%, not a coin flip.
        sigma = 0.002
        spot = 100_000 * math.exp(sigma * math.sqrt(8))
        probability = predict_up(spot, 100_000, 8.5, sigma)
        self.assertGreater(probability, 0.8)


if __name__ == "__main__":
    unittest.main()
