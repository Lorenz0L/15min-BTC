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


def chart_confirms(side, chart_side=None, pattern=None):
    """True when the chart or short pattern agrees and neither fights the side."""
    against = "DOWN" if side == "UP" else "UP"
    chart_side = chart_side or "FLAT"
    pattern = pattern or "FLAT"
    if chart_side == against or pattern == against:
        return False
    return chart_side == side or pattern == side


def high_confidence_side(
    p_up,
    max_prob=0.69,
    chart_side=None,
    pattern=None,
    spot=None,
    strike=None,
):
    """Return UP or DOWN when a high chance is backed by the chart and price."""
    if p_up is None or spot is None or strike is None:
        return None
    if p_up > max_prob:
        side, on_side = "UP", spot >= strike
    elif (1.0 - p_up) > max_prob:
        side, on_side = "DOWN", spot <= strike
    else:
        return None
    if on_side and chart_confirms(side, chart_side, pattern):
        return side
    return None


def choose_signal(
    p_up,
    min_prob=0.55,
    max_prob=0.69,
    chart_side=None,
    spot=None,
    strike=None,
    pattern=None,
    yes_ask=None,
    no_ask=None,
    margin=None,
    mins_left=None,
    min_chance=None,
    max_mins=None,
    max_ask=None,
    require_edge=True,
    min_ask=None,
):
    """Pick UP, DOWN, or SKIP for the main paper desk.

    The main buy needs a high chance, BTC on that side of the target, and a
    price that still clears the fee margin. Early in the window the chance
    bar is higher.
    Chart and pattern stay in the model. They are not a separate buy switch.
    The unused band arguments remain so older callers still run.
    """
    from kalshi_btc.gates import safe_signal

    return safe_signal(
        p_up,
        yes_ask,
        no_ask,
        spot,
        strike,
        mins_left,
        margin,
        min_chance=min_chance,
        max_mins=max_mins,
        max_ask=max_ask,
        require_edge=require_edge,
        min_ask=min_ask,
    )
