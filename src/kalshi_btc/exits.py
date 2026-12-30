"""Stop, take profit, and the rising floor that replaces an immediate take-profit sale."""

from kalshi_btc import config


def stop_price(entry, stop_pct):
    if stop_pct is None or entry is None:
        return None
    return entry * (1 - stop_pct / 100)


def take_price(entry, take_pct):
    if take_pct is None or entry is None:
        return None
    return entry * (1 + take_pct / 100)


def floor_price(peak, gap=None):
    if peak is None:
        return None
    gap = config.FLOOR_GAP if gap is None else gap
    return max(0.01, peak - gap)


def decide_exit(entry, bid, peak, stop_pct, take_pct, floor_on=None, gap=None):
    """Choose an exit and the peak to remember.

    Returns (reason, peak, floor). Reason is None while the trade stays open.
    The rising floor arms only after the bid reaches take profit. After that,
    the floor follows the high and the trade sells if the bid falls back to it.
    """
    if floor_on is None:
        floor_on = config.RISING_FLOOR
    stop = stop_price(entry, stop_pct)
    take = take_price(entry, take_pct)
    armed = bool(floor_on and take is not None and take < 1 and peak is not None)

    if not armed and stop is not None and bid <= stop:
        return "STOP LOSS", peak, None
    if not armed and take is not None and bid >= take:
        if floor_on and take < 1:
            peak = bid
            floor = floor_price(peak, gap)
            if bid <= floor:
                return "RISING FLOOR", peak, floor
            return None, peak, floor
        return "TAKE PROFIT", peak, None
    if not armed:
        return None, peak, None

    peak = max(peak, bid)
    floor = floor_price(peak, gap)
    if bid <= floor:
        return "RISING FLOOR", peak, floor
    if stop is not None and bid <= stop:
        return "STOP LOSS", peak, floor
    return None, peak, floor
