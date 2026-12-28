"""Kalshi taker fee estimate.

Schedule effective July 7, 2026:
    fee = round_up(M * 0.07 * C * P * (1 - P))

The published table rounds a 1-contract fee up to the next cent
(1 contract at $0.50 costs $0.02). Recheck the current fee schedule
if Kalshi changes it. This is an estimate for research, not a bill.
"""

import math

from kalshi_btc.config import FEE_MULTIPLIER, PAPER_CONTRACTS, TAKER_FEE_RATE


def taker_fee(price, contracts=PAPER_CONTRACTS, multiplier=FEE_MULTIPLIER):
    """Fee in dollars for taking `contracts` at `price`."""
    if price is None or not 0 < price < 1 or contracts <= 0:
        return None
    raw = multiplier * TAKER_FEE_RATE * contracts * price * (1 - price)
    # Round up to the next cent. The epsilon keeps a value that is already
    # an exact cent from jumping to the next cent because of binary floats.
    cents = math.ceil(raw * 100 - 1e-9)
    return cents / 100
