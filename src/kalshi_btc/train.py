"""Train a probability correction from settled windows.

One snapshot per window is used, the one closest to 8 minutes left. The
trained model stays off until it beats the baseline on later windows.
"""

import json
import math

import numpy as np

from kalshi_btc.config import MIN_TRAIN_WINDOWS, TRAIN_HOLDOUT_WINDOWS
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


def training_rows(conn):
    """One settled snapshot per window, oldest first."""
    return conn.execute(
        """
        SELECT s.ticker, s.p_up, s.mins_left, s.chart_side, r.result, r.settled_ts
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


def features(p_up, mins_left, chart_side):
    chart_up = 1.0 if chart_side == "UP" else 0.0
    chart_down = 1.0 if chart_side == "DOWN" else 0.0
    mins = 8.0 if mins_left is None else float(mins_left)
    return np.array([1.0, _logit(p_up), chart_up, chart_down, mins / 15.0], dtype=float)


def fit(rows, l2=0.05, steps=800, lr=0.2):
    if not rows:
        return None
    x = np.vstack([features(row["p_up"], row["mins_left"], row["chart_side"]) for row in rows])
    y = np.array([1.0 if row["result"] == "yes" else 0.0 for row in rows], dtype=float)
    # Start from the baseline formula, then let settled windows adjust it.
    weights = np.array([0.0, 1.0, 0.0, 0.0, 0.0], dtype=float)
    n = len(rows)
    for _ in range(steps):
        logits = x @ weights
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
        grad = (x.T @ (probs - y)) / n
        penalty = l2 * weights
        penalty[0] = 0.0
        weights -= lr * (grad + penalty)
    return weights


def apply_weights(weights, p_up, mins_left, chart_side):
    if weights is None or p_up is None:
        return p_up
    score = float(features(p_up, mins_left, chart_side) @ np.asarray(weights, dtype=float))
    return _sigmoid(score)


def walk_forward(rows, holdout=TRAIN_HOLDOUT_WINDOWS):
    if len(rows) <= holdout:
        return None
    baseline = []
    trained = []
    for index in range(len(rows) - holdout, len(rows)):
        weights = fit(rows[:index])
        row = rows[index]
        outcome = 1.0 if row["result"] == "yes" else 0.0
        baseline.append((row["p_up"], outcome))
        trained.append((apply_weights(weights, row["p_up"], row["mins_left"], row["chart_side"]), outcome))
    return {
        "windows": holdout,
        "baseline_brier": brier(baseline),
        "trained_brier": brier(trained),
    }


def save_model(conn, payload):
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


def apply_trained(conn, p_up, mins_left, chart_side):
    state = load_model(conn)
    if not state.get("active") or p_up is None:
        return p_up
    return apply_weights(state.get("weights"), p_up, mins_left, chart_side)


def retrain(conn):
    rows = training_rows(conn)
    report = walk_forward(rows) if len(rows) >= MIN_TRAIN_WINDOWS else None
    active = bool(
        report
        and report["trained_brier"] is not None
        and report["baseline_brier"] is not None
        and report["trained_brier"] < report["baseline_brier"]
    )
    weights = fit(rows) if rows else None
    if len(rows) < MIN_TRAIN_WINDOWS:
        reason = f"collecting: {len(rows)}/{MIN_TRAIN_WINDOWS} settled windows"
    elif active:
        reason = "trained model beat the baseline on later windows"
    else:
        reason = "trained model did not beat the baseline on later windows"
    payload = {
        "active": active,
        "windows": len(rows),
        "reason": reason,
        "weights": None if weights is None else [float(value) for value in weights],
        "walk_forward": report,
    }
    save_model(conn, payload)
    return payload


def maybe_retrain(conn, settled_count):
    if not settled_count:
        return None
    return retrain(conn)
