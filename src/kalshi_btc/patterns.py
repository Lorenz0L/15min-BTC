"""Read candlesticks and short trends from OHLC candles.

These are measurements, not buy signals. A pattern is used live only after
later windows show that it improves the probability.
"""


def _ohlc(candle):
    if isinstance(candle, dict):
        return (
            float(candle["open"]),
            float(candle["high"]),
            float(candle["low"]),
            float(candle["close"]),
        )
    # Coinbase rows are [time, low, high, open, close, volume].
    return float(candle[3]), float(candle[2]), float(candle[1]), float(candle[4])


def candle_shape(candle):
    open_, high, low, close = _ohlc(candle)
    span = high - low
    body = 0.0 if span <= 0 else (close - open_) / span
    upper = 0.0 if span <= 0 else (high - max(open_, close)) / span
    lower = 0.0 if span <= 0 else (min(open_, close) - low) / span
    return {
        "body": body,
        "upper_wick": upper,
        "lower_wick": lower,
        "bull": close > open_,
        "bear": close < open_,
    }


def _engulfing(prev, last):
    prev_open, _, _, prev_close = _ohlc(prev)
    last_open, _, _, last_close = _ohlc(last)
    if prev_close < prev_open and last_close > last_open:
        if last_open <= prev_close and last_close >= prev_open:
            return "UP"
    if prev_close > prev_open and last_close < last_open:
        if last_open >= prev_close and last_close <= prev_open:
            return "DOWN"
    return None


def read_candles(candles):
    """Return named readings from oldest-to-newest candles."""
    empty = {
        "body": 0.0,
        "upper_wick": 0.0,
        "lower_wick": 0.0,
        "trend": "FLAT",
        "candle_pattern": "FLAT",
        "engulfing": "FLAT",
        "three": "FLAT",
        "volume_side": "FLAT",
    }
    if not candles or len(candles) < 4:
        return empty
    last = candle_shape(candles[-1])
    engulfing = _engulfing(candles[-2], candles[-1]) or "FLAT"
    volumes = []
    for candle in candles:
        if isinstance(candle, dict) and candle.get("volume") is not None:
            volumes.append(float(candle["volume"]))
    volume_side = "FLAT"
    if len(volumes) >= 8:
        typical = sorted(volumes[-8:-1])[len(volumes[-8:-1]) // 2]
        if typical > 0 and volumes[-1] >= typical * 1.2:
            if last["bull"]:
                volume_side = "UP"
            elif last["bear"]:
                volume_side = "DOWN"
    closes = [_ohlc(candle)[3] for candle in candles]
    three = "FLAT"
    if closes[-1] > closes[-2] > closes[-3]:
        three = "UP"
    elif closes[-1] < closes[-2] < closes[-3]:
        three = "DOWN"
    trend = "FLAT"
    if len(closes) >= 13 and closes[-13] > 0:
        change = closes[-1] / closes[-13] - 1.0
        if change > 0.0015:
            trend = "UP"
        elif change < -0.0015:
            trend = "DOWN"
    pattern = "FLAT"
    if last["lower_wick"] >= 0.55 and last["body"] > -0.15 and last["upper_wick"] <= 0.25:
        pattern = "UP"  # hammer / long lower wick
    elif last["upper_wick"] >= 0.55 and last["body"] < 0.15 and last["lower_wick"] <= 0.25:
        pattern = "DOWN"  # shooting star / long upper wick
    elif engulfing != "FLAT":
        pattern = engulfing
    elif three != "FLAT":
        pattern = three
    elif abs(last["body"]) <= 0.12:
        pattern = "FLAT"  # doji, no direction
    return {
        "body": last["body"],
        "upper_wick": last["upper_wick"],
        "lower_wick": last["lower_wick"],
        "trend": trend,
        "candle_pattern": pattern,
        "engulfing": engulfing,
        "three": three,
        "volume_side": volume_side,
    }


def feature_values(reading):
    reading = reading or {}
    trend = reading.get("trend") or "FLAT"
    pattern = reading.get("candle_pattern") or "FLAT"
    return [
        float(reading.get("body") or 0.0),
        float(reading.get("upper_wick") or 0.0),
        float(reading.get("lower_wick") or 0.0),
        1.0 if trend == "UP" else 0.0,
        1.0 if trend == "DOWN" else 0.0,
        1.0 if pattern == "UP" else 0.0,
        1.0 if pattern == "DOWN" else 0.0,
    ]
