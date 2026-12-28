"""Starter probability model.

Assumes the BTC price follows a random walk and asks: given the current
distance from the target, the time left, and recent volatility, how likely
is the window to settle Up?

This is a baseline, not a trading edge. It uses Coinbase BTC-USD, while
Kalshi settles on the CF Benchmarks BRTI 60-second average. Close windows
can disagree with the official result for that reason alone.
"""

import math


def predict_up(spot, strike, mins_left, sigma_per_minute):
    """Return P(settle >= strike), or None if the inputs cannot support a guess."""
    if spot is None or strike is None or sigma_per_minute is None:
        return None
    if spot <= 0 or strike <= 0 or mins_left <= 0 or sigma_per_minute <= 0:
        return None

    # Settlement is the average of the final minute, so the uncertain horizon
    # is a bit shorter than the clock time left. Floor at a few seconds so a
    # late scan does not divide by zero.
    horizon = max(mins_left - 0.5, 0.05)
    z = math.log(spot / strike) / (sigma_per_minute * math.sqrt(horizon))
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def choose_signal(p_up, yes_ask, no_ask, fee_fn, min_edge):
    """Pick UP, DOWN, or SKIP.

    A side is interesting only when the model's probability beats the price
    you would pay, plus the taker fee, plus a safety margin.
    """
    if p_up is None:
        return "SKIP", None

    best_side = "SKIP"
    best_edge = None
    for side, prob, ask in (("UP", p_up, yes_ask), ("DOWN", 1.0 - p_up, no_ask)):
        fee = fee_fn(ask)
        if fee is None:
            continue
        edge = prob - ask - fee
        if edge > min_edge and (best_edge is None or edge > best_edge):
            best_side = side
            best_edge = edge
    return best_side, best_edge
