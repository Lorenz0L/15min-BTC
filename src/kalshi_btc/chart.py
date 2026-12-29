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


def chart_pattern(closes):
    """Return UP, DOWN, or FLAT from the last few 1-minute closes."""
    if len(closes) < 8 or min(closes[-8:]) <= 0:
        return "FLAT"

    recent = closes[-4:]
    if all(newer > older for older, newer in zip(recent, recent[1:])):
        return "UP"
    if all(newer < older for older, newer in zip(recent, recent[1:])):
        return "DOWN"

    prior_low = min(closes[-8:-4])
    recent_low = min(recent)
    prior_high = max(closes[-8:-4])
    recent_high = max(recent)
    if recent_low > prior_low and closes[-1] > closes[-5] and recent_high >= prior_high:
        return "UP"
    if recent_high < prior_high and closes[-1] < closes[-5] and recent_low <= prior_low:
        return "DOWN"
    return "FLAT"
