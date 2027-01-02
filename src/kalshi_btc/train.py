"""Train a probability correction from settled windows.

One snapshot per window is used, the one closest to 8 minutes left. The
trained model stays off until it beats the baseline on later windows.
A richer model replaces the live model only when those later windows
also beat the model that is already live.
"""

import json
import math

import numpy as np

from kalshi_btc.config import MIN_TRAIN_WINDOWS, TRAIN_HOLDOUT_WINDOWS, TRAIN_REFIT_EVERY
from kalshi_btc.patterns import feature_values
from kalshi_btc.predictor import predict_up
from kalshi_btc.score import brier


def _logit(probability):
    clipped = min(max(probability, 0.02), 0.98)
    return math.log(clipped / (1.0 - clipped))


def _sigmoid(value):
    if value >= 0:
        exp = math.exp(-value)
        return 1.0 / (1.0 + exp)
    exp = math.exp(value)
    return exp / (1.0 + exp)


def _row_value(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def training_rows(conn):
    """One settled snapshot per window, oldest first.

    Stored chances may already include a trained correction. Training has to
    start from the raw formula, or each retrain corrects its own last answer.
    """
    rows = conn.execute(
        """
        SELECT s.ticker, s.p_up, s.spot, s.strike, s.sigma, s.mins_left, s.chart_side, s.pattern,
               s.body, s.upper_wick, s.lower_wick, s.trend, s.candle_pattern,
               r.result, r.settled_ts
        FROM snapshots s
        JOIN results r ON r.ticker = s.ticker
        WHERE r.result IN ('yes', 'no')
          AND s.p_up IS NOT NULL
          AND s.id = (
              SELECT s2.id FROM snapshots s2
              WHERE s2.ticker = s.ticker
                AND s2.p_up IS NOT NULL
              ORDER BY ABS(s2.mins_left - 8.0), s2.id
              LIMIT 1
          )
        ORDER BY COALESCE(r.settled_ts, 0), s.ticker
        """
    ).fetchall()
    cleaned = []
    for row in rows:
        row = dict(row)
        raw = predict_up(row["spot"], row["strike"], row["mins_left"], row["sigma"])
        if raw is not None:
            row["p_up"] = raw
        cleaned.append(row)
    return cleaned


def _reading_from_row(row):
    return {
        "body": _row_value(row, "body", 0.0),
        "upper_wick": _row_value(row, "upper_wick", 0.0),
        "lower_wick": _row_value(row, "lower_wick", 0.0),
        "trend": _row_value(row, "trend", "FLAT"),
        "candle_pattern": _row_value(row, "candle_pattern", "FLAT"),
    }


def features(p_up, mins_left, chart_side, pattern=None, with_pattern=True, reading=None, with_candles=False):
    chart_up = 1.0 if chart_side == "UP" else 0.0
    chart_down = 1.0 if chart_side == "DOWN" else 0.0
    mins = 8.0 if mins_left is None else float(mins_left)
    values = [1.0, _logit(p_up), chart_up, chart_down, mins / 15.0]
    if with_pattern or with_candles:
        values.append(1.0 if pattern == "UP" else 0.0)
        values.append(1.0 if pattern == "DOWN" else 0.0)
    if with_candles:
        values.extend(feature_values(reading))
    return np.array(values, dtype=float)


def fit(rows, with_pattern=True, with_candles=False, l2=0.05, steps=800, lr=0.2):
    if not rows:
        return None
    x = np.vstack(
        [
            features(
                row["p_up"],
                row["mins_left"],
                row["chart_side"],
                _row_value(row, "pattern"),
                with_pattern=with_pattern,
                reading=_reading_from_row(row),
                with_candles=with_candles,
            )
            for row in rows
        ]
    )
    y = np.array([1.0 if row["result"] == "yes" else 0.0 for row in rows], dtype=float)
    # Start from the baseline formula, then let settled windows adjust it.
    weights = np.zeros(x.shape[1], dtype=float)
    weights[1] = 1.0
    n = len(rows)
    for _ in range(steps):
        logits = x @ weights
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
        grad = (x.T @ (probs - y)) / n
        penalty = l2 * weights
        penalty[0] = 0.0
        weights -= lr * (grad + penalty)
    return weights


def apply_weights(weights, p_up, mins_left, chart_side, pattern=None, reading=None):
    if weights is None or p_up is None:
        return p_up
    vector = np.asarray(weights, dtype=float)
    with_candles = len(vector) >= 14
    with_pattern = len(vector) >= 7
    score = float(
        features(
            p_up,
            mins_left,
            chart_side,
            pattern,
            with_pattern=with_pattern,
            reading=reading,
            with_candles=with_candles,
        )
        @ vector
    )
    return _sigmoid(score)


def walk_forward(rows, holdout=TRAIN_HOLDOUT_WINDOWS, with_pattern=True, with_candles=False):
    if len(rows) <= holdout:
        return None
    baseline = []
    trained = []
    start = len(rows) - holdout
    weights = None
    for index in range(start, len(rows)):
        if (index - start) % TRAIN_REFIT_EVERY == 0:
            weights = fit(rows[:index], with_pattern=with_pattern, with_candles=with_candles)
        row = rows[index]
        outcome = 1.0 if row["result"] == "yes" else 0.0
        baseline.append((row["p_up"], outcome))
        trained.append(
            (
                apply_weights(
                    weights,
                    row["p_up"],
                    row["mins_left"],
                    row["chart_side"],
                    _row_value(row, "pattern"),
                    _reading_from_row(row),
                ),
                outcome,
            )
        )
    return {
        "windows": holdout,
        "baseline_brier": brier(baseline),
        "trained_brier": brier(trained),
    }


def save_model(conn, payload):
    previous = load_model(conn)
    if "candle_study" not in payload and previous.get("candle_study"):
        payload = dict(payload)
        payload["candle_study"] = previous["candle_study"]
    from kalshi_btc.changelog import log_change_if_changed, log_rule_if_changed

    log_change_if_changed(
        conn,
        "live model",
        f"{previous.get('features', 'baseline')} active={previous.get('active')}",
        f"{payload.get('features', 'baseline')} active={payload.get('active')}",
    )
    log_rule_if_changed(
        conn,
        "model rule",
        previous.get("reason", "not trained yet"),
        payload.get("reason", "not trained yet"),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('model_state', ?)",
        (json.dumps(payload),),
    )
    conn.commit()


def load_model(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'model_state'"
    ).fetchone()
    if row is None:
        return {"active": False, "windows": 0, "reason": "not trained yet"}
    return json.loads(row["value"])


def apply_trained(conn, p_up, mins_left, chart_side, pattern=None, reading=None):
    state = load_model(conn)
    if not state.get("active") or p_up is None:
        return p_up
    return apply_weights(state.get("weights"), p_up, mins_left, chart_side, pattern, reading)


def _beats_baseline(report):
    return bool(
        report
        and report["trained_brier"] is not None
        and report["baseline_brier"] is not None
        and report["trained_brier"] < report["baseline_brier"]
    )


def retrain(conn):
    rows = training_rows(conn)
    plain = walk_forward(rows, with_pattern=False) if len(rows) >= MIN_TRAIN_WINDOWS else None
    rich = walk_forward(rows, with_pattern=True) if len(rows) >= MIN_TRAIN_WINDOWS else None
    candle_rows = [row for row in rows if _row_value(row, "candle_pattern") is not None]
    candles = (
        walk_forward(candle_rows, with_pattern=True, with_candles=True)
        if len(candle_rows) >= MIN_TRAIN_WINDOWS
        else None
    )
    use_candles = _beats_baseline(candles) and (
        not _beats_baseline(rich) or candles["trained_brier"] <= rich["trained_brier"] + 1e-12
    ) and (
        not _beats_baseline(plain) or candles["trained_brier"] <= plain["trained_brier"] + 1e-12
    )
    use_rich = (not use_candles) and _beats_baseline(rich) and (
        not _beats_baseline(plain) or rich["trained_brier"] <= plain["trained_brier"] + 1e-12
    )
    use_plain = _beats_baseline(plain) and not use_rich and not use_candles
    if use_candles:
        chosen, report, with_pattern, with_candles = "candles", candles, True, True
        reason = "candle model beat the baseline and the simpler models on later windows"
        fit_rows = candle_rows
    elif use_rich:
        chosen, report, with_pattern, with_candles = "pattern", rich, True, False
        reason = "pattern model beat the baseline and the chart-only model on later windows"
        fit_rows = rows
    elif use_plain:
        chosen, report, with_pattern, with_candles = "chart", plain, False, False
        reason = "chart model beat the baseline on later windows"
        fit_rows = rows
    else:
        chosen, report, with_pattern, with_candles = "baseline", candles or rich or plain, True, False
        reason = "trained model did not beat the baseline on later windows"
        fit_rows = rows
    weights = fit(fit_rows, with_pattern=with_pattern, with_candles=with_candles) if fit_rows else None
    if len(rows) < MIN_TRAIN_WINDOWS:
        reason = f"collecting: {len(rows)}/{MIN_TRAIN_WINDOWS} settled windows"
        chosen = "baseline"
    payload = {
        "active": chosen != "baseline" and len(rows) >= MIN_TRAIN_WINDOWS,
        "windows": len(rows),
        "reason": reason,
        "features": chosen,
        "weights": None if weights is None else [float(value) for value in weights],
        "walk_forward": report,
    }
    save_model(conn, payload)
    return payload


def maybe_retrain(conn, settled_count):
    state = load_model(conn)
    behind = len(training_rows(conn)) > int(state.get("windows") or 0)
    if not settled_count and not behind:
        return None
    return retrain(conn)
