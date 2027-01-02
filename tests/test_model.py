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
    def test_skip_when_asks_are_missing(self):
        side, edge = choose_signal(0.62)
        self.assertEqual(side, "SKIP")
        self.assertIsNone(edge)

    def test_skip_a_cheap_underdog_even_when_the_price_test_clears(self):
        side, edge = choose_signal(
            0.37,
            spot=99_900,
            strike=100_000,
            mins_left=6,
            yes_ask=0.30,
            no_ask=0.71,
        )
        self.assertEqual(side, "SKIP")
        self.assertLess(edge, 0.90)

    def test_skip_when_ask_is_richer_than_the_chance(self):
        side, edge = choose_signal(
            0.92,
            spot=100_400,
            strike=100_000,
            mins_left=6,
            yes_ask=0.90,
            no_ask=0.12,
        )
        self.assertEqual(side, "SKIP")
        self.assertLess(edge, 0.05)

    def test_down_when_the_high_chance_and_price_both_clear(self):
        side, edge = choose_signal(
            0.08,
            spot=99_600,
            strike=100_000,
            mins_left=6,
            yes_ask=0.20,
            no_ask=0.80,
        )
        self.assertEqual(side, "DOWN")
        self.assertAlmostEqual(edge, 0.92 - 0.80 - 0.02)

    def test_chart_alone_does_not_buy_an_expensive_contract(self):
        side, edge = choose_signal(
            0.92,
            chart_side="UP",
            pattern="UP",
            spot=100_400,
            strike=100_000,
            mins_left=6,
            yes_ask=0.90,
            no_ask=0.12,
        )
        self.assertEqual(side, "SKIP")
        self.assertLess(edge, 0.05)

    def test_high_chance_buys_only_when_the_price_is_cheap_enough(self):
        side, edge = choose_signal(
            0.92,
            spot=100_400,
            strike=100_000,
            mins_left=6,
            yes_ask=0.80,
            no_ask=0.22,
        )
        self.assertEqual(side, "UP")
        self.assertAlmostEqual(edge, 0.92 - 0.80 - 0.02)

    def test_skip_a_high_chance_while_too_much_time_remains(self):
        side, edge = choose_signal(
            0.92,
            spot=100_400,
            strike=100_000,
            mins_left=10,
            yes_ask=0.80,
            no_ask=0.22,
        )
        self.assertEqual(side, "SKIP")
        self.assertGreater(edge, 0.05)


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
