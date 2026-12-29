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
):
    """Pick UP, DOWN, or SKIP from the model, chart, and pattern.

    Contract price is ignored. A normal buy needs the model's chance inside
    the allowed band. A high chance can still buy when the chart or pattern
    agrees and BTC is already on that side of the target. A long shot needs
    the chart moving toward that side.
    """
    if p_up is None:
        return "SKIP", None

    if min_prob <= p_up <= max_prob:
        return "UP", p_up
    p_down = 1.0 - p_up
    if min_prob <= p_down <= max_prob:
        return "DOWN", p_down

    high = high_confidence_side(
        p_up,
        max_prob=max_prob,
        chart_side=chart_side,
        pattern=pattern,
        spot=spot,
        strike=strike,
    )
    if high == "UP":
        return "UP", p_up
    if high == "DOWN":
        return "DOWN", p_down

    return _longshot(chart_side, spot, strike)


def _longshot(chart_side, spot, strike):
    if chart_side not in ("UP", "DOWN") or spot is None or strike is None:
        return "SKIP", None
    if chart_side == "UP" and spot < strike:
        return "UP", None
    if chart_side == "DOWN" and spot > strike:
        return "DOWN", None
    return "SKIP", None
