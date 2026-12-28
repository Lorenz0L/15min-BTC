"""Read recent Coinbase candles as a simple chart.

This is not a picture of the Kalshi screen. It measures whether BTC has been
rising or falling over the last 5 and 15 minutes.
"""

import math


def chart_bias(closes, sigma_per_minute):
    """Return UP, DOWN, or FLAT from oldest-to-newest 1-minute closes."""
    if sigma_per_minute is None or sigma_per_minute <= 0 or len(closes) < 16:
        return "FLAT"
    if closes[-1] <= 0 or closes[-6] <= 0 or closes[-16] <= 0:
        return "FLAT"

    ret_5 = math.log(closes[-1] / closes[-6])
    ret_15 = math.log(closes[-1] / closes[-16])
    threshold = 0.5 * sigma_per_minute * math.sqrt(5)

    if ret_5 > threshold and ret_15 > 0:
        return "UP"
    if ret_5 < -threshold and ret_15 < 0:
        return "DOWN"
    return "FLAT"
