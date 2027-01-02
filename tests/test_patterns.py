import unittest

from kalshi_btc.patterns import read_candles


def candle(open_, high, low, close):
    return {"open": open_, "high": high, "low": low, "close": close}


class PatternTests(unittest.TestCase):
    def test_three_rising_closes_are_read_as_up(self):
        candles = [
            candle(100, 101, 99, 100),
            candle(100, 102, 100, 101),
            candle(101, 103, 101, 102),
            candle(102, 104, 102, 103),
        ]
        self.assertEqual(read_candles(candles)["three"], "UP")

    def test_bullish_engulfing_is_read_as_up(self):
        candles = [
            candle(100, 101, 99, 100.5),
            candle(101, 102, 100, 101),
            candle(104, 105, 103, 103.2),
            candle(103, 106, 102.5, 105.5),
        ]
        self.assertEqual(read_candles(candles)["engulfing"], "UP")

    def test_long_lower_wick_is_read_as_up(self):
        candles = [
            candle(100, 101, 99, 100),
            candle(100, 101, 99, 100),
            candle(100, 101, 99, 100),
            candle(100, 100.4, 96, 100.2),
        ]
        self.assertEqual(read_candles(candles)["candle_pattern"], "UP")

    def test_high_volume_up_candle_is_read_as_up(self):
        candles = [
            {"open": 100, "high": 101, "low": 99, "close": 100.2, "volume": 10},
            {"open": 100, "high": 101, "low": 99, "close": 100.1, "volume": 10},
            {"open": 100, "high": 101, "low": 99, "close": 100.3, "volume": 11},
            {"open": 100, "high": 101, "low": 99, "close": 100.2, "volume": 9},
            {"open": 100, "high": 101, "low": 99, "close": 100.4, "volume": 10},
            {"open": 100, "high": 101, "low": 99, "close": 100.1, "volume": 10},
            {"open": 100, "high": 101, "low": 99, "close": 100.2, "volume": 12},
            {"open": 100.2, "high": 102, "low": 100, "close": 101.6, "volume": 20},
        ]
        self.assertEqual(read_candles(candles)["volume_side"], "UP")


if __name__ == "__main__":
    unittest.main()
