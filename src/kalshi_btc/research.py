"""Download BTC candles, train a 15-minute model, and test later periods.

This does not place trades. Kalshi profit still has to be scored on the
asks stored by the collector.
"""

import os
import time

import numpy as np
import pandas as pd
import requests
from requests import HTTPError

from kalshi_btc.config import COINBASE_BASE, KALSHI_BASE, SERIES
from kalshi_btc.db import connect
from kalshi_btc.market_data import get_json
from kalshi_btc.patterns import read_candles
from kalshi_btc.review import print_review, review_rules
from kalshi_btc.score import brier

FILE = "btc_5m.csv"
START = "2019-01-01"
BASE = ["distance", "elapsed"]
ALL = BASE + ["momentum", "volatility", "volume", "body", "upper_wick", "lower_wick"]


def download(path=FILE, start=START):
    begin = int(pd.Timestamp(start, tz="UTC").timestamp())
    end = int(time.time()) - 300
    rows = []
    iso = lambda stamp: pd.Timestamp(stamp, unit="s", tz="UTC").isoformat()
    while begin < end:
        chunk_end = min(begin + 299 * 300, end)
        payload = None
        for attempt in range(5):
            response = requests.get(
                f"{COINBASE_BASE}/candles",
                timeout=20,
                params={"granularity": 300, "start": iso(begin), "end": iso(chunk_end)},
            )
            if response.ok:
                payload = response.json()
                break
            time.sleep(2 ** attempt)
        if payload is None:
            response.raise_for_status()
        rows += payload
        begin += 300 * 300
        print(f"\rDownloaded to {iso(min(begin, end))[:10]}", end="")
        time.sleep(0.2)
    frame = pd.DataFrame(rows, columns=["time", "low", "high", "open", "close", "volume"])
    frame.drop_duplicates("time").sort_values("time").to_csv(path, index=False)
    print()
    return path


def build(frame):
    """One row per decision point: 5 or 10 minutes into a 15-minute window."""
    frame = frame.copy()
    ret = np.log(frame.close / frame.close.shift())
    frame["vol"] = ret.rolling(48).std()
    frame["momentum"] = np.log(frame.close / frame.close.shift(12)) / frame.vol
    frame["volume_r"] = frame.volume / frame.volume.rolling(48).mean()
    frame["window"] = frame.time - frame.time % 900
    grouped = frame.groupby("window")
    frame["target"] = grouped.open.transform("first")
    frame["final"] = grouped.close.transform("last")
    frame = frame[grouped.time.transform("size") == 3]
    frame = frame[frame.time % 900 < 600].copy()
    frame["elapsed"] = frame.time % 900 / 60 + 5
    left = (15 - frame.elapsed) / 5
    span = (frame.high - frame.low).replace(0, np.nan)
    frame["distance"] = np.log(frame.close / frame.target) / (frame.vol * np.sqrt(left))
    frame["volatility"] = frame.vol
    frame["volume"] = frame.volume_r
    frame["body"] = ((frame.close - frame.open) / span).fillna(0)
    frame["upper_wick"] = ((frame.high - frame[["open", "close"]].max(axis=1)) / span).fillna(0)
    frame["lower_wick"] = ((frame[["open", "close"]].min(axis=1) - frame.low) / span).fillna(0)
    frame["up"] = (frame.final > frame.target).astype(int)
    return frame.replace([np.inf, -np.inf], np.nan).dropna(subset=ALL)


def _fit(train, cols):
    values = train[cols].to_numpy(dtype=float)
    mean = values.mean(axis=0)
    std = values.std(axis=0)
    std[std == 0] = 1.0
    scaled = (values - mean) / std
    design = np.column_stack([np.ones(len(scaled)), scaled])
    target = train.up.to_numpy(dtype=float)
    weights = np.zeros(design.shape[1])
    for _ in range(400):
        logits = design @ weights
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
        weights -= 0.2 * ((design.T @ (probs - target)) / len(target) + 0.01 * weights)
    return weights, mean, std


def _predict(model, frame, cols):
    weights, mean, std = model
    scaled = (frame[cols].to_numpy(dtype=float) - mean) / std
    design = np.column_stack([np.ones(len(scaled)), scaled])
    logits = design @ weights
    return 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))


def evaluate(data):
    month = 30 * 86400
    last = data.time.max()
    lines = ["test period   history  features  Brier    accuracy"]
    print(lines[0])
    for index in (3, 2, 1):
        start = last - 2 * index * month
        test = data[(data.time > start) & (data.time <= start + 2 * month)]
        # One row per window, the 10-minute mark, so the same window is not counted twice.
        test = test.sort_values("elapsed").groupby("window", as_index=False).tail(1)
        for name, months in (("1 year", 12), ("all", None)):
            train = data[data.window < test.window.min()]
            if months:
                train = train[train.time > start - months * month]
            train = train.sort_values("elapsed").groupby("window", as_index=False).tail(1)
            for label, cols in (("basic", BASE), ("all", ALL)):
                if train.empty or test.empty:
                    continue
                model = _fit(train, cols)
                probs = _predict(model, test, cols)
                pairs = list(zip(probs, test.up.to_numpy(dtype=float)))
                accuracy = float(((probs > 0.5) == test.up.to_numpy()).mean())
                line = (
                    f"{4 - index:<13} {name:<8} {label:<9} "
                    f"{brier(pairs):.4f}   {accuracy:.1%}"
                )
                print(line)
                lines.append(line)
    return lines


NAMED = ("trend", "candle_pattern", "engulfing", "three")


def score_patterns(frame):
    """Score named candle readings on the latest 6 months, after earlier history."""
    data = frame.sort_values("time").reset_index(drop=True)
    last = float(data.time.max())
    cutoff = last - 180 * 86400
    rows = []
    recent = []
    window_rows = []
    current = None
    for candle in data.itertuples(index=False):
        window = int(candle.time) - int(candle.time) % 900
        if current is None:
            current = window
        if window != current:
            if len(window_rows) == 3 and len(recent) >= 4:
                # The last two candles of the finished window were not known
                # at the 10-minute decision, so read the history before them.
                known = recent[:-1]
                reading = read_candles(known)
                target = float(window_rows[0].open)
                final = float(window_rows[-1].close)
                rows.append(
                    {
                        "time": current,
                        "up": int(final > target),
                        **{name: reading[name] for name in NAMED},
                    }
                )
            window_rows = []
            current = window
        window_rows.append(candle)
        recent.append(
            {
                "open": float(candle.open),
                "high": float(candle.high),
                "low": float(candle.low),
                "close": float(candle.close),
            }
        )
        if len(recent) > 16:
            recent.pop(0)
    if len(window_rows) == 3 and len(recent) >= 4:
        known = recent[:-1]
        reading = read_candles(known)
        rows.append(
            {
                "time": current,
                "up": int(float(window_rows[-1].close) > float(window_rows[0].open)),
                **{name: reading[name] for name in NAMED},
            }
        )
    later = [row for row in rows if row["time"] >= cutoff]
    lines = ["pattern                 side   later windows   settled up"]
    print(lines[0])
    summary = []
    for name in NAMED:
        for side in ("UP", "DOWN"):
            hits = [row for row in later if row[name] == side]
            if len(hits) < 30:
                continue
            up_rate = sum(row["up"] for row in hits) / len(hits)
            line = f"{name:<22} {side:<6} {len(hits):<14} {up_rate:.1%}"
            print(line)
            lines.append(line)
            summary.append({"name": name, "side": side, "windows": len(hits), "up_rate": up_rate})
    return lines, summary


def score_snapshots(conn):
    """Score the chart and pattern labels already stored on settled snapshots."""
    rows = conn.execute(
        """
        SELECT s.chart_side, s.pattern, s.candle_pattern, s.trend, r.result
        FROM snapshots s
        JOIN results r ON r.ticker = s.ticker
        WHERE r.result IN ('yes', 'no')
          AND s.p_up IS NOT NULL
          AND s.id = (
              SELECT s2.id FROM snapshots s2
              WHERE s2.ticker = s.ticker AND s2.p_up IS NOT NULL
              ORDER BY ABS(s2.mins_left - 8.0), s2.id
              LIMIT 1
          )
        """
    ).fetchall()
    lines = ["stored snapshot labels"]
    for field in ("chart_side", "pattern", "candle_pattern", "trend"):
        for side in ("UP", "DOWN"):
            hits = [row for row in rows if row[field] == side]
            if not hits:
                continue
            up_rate = sum(1 for row in hits if row["result"] == "yes") / len(hits)
            line = f"{field} {side}: {len(hits)} windows, settled up {up_rate:.0%}"
            print(line)
            lines.append(line)
    return lines


def backfill_results(conn):
    """Store settled Kalshi windows the collector has not seen yet."""
    added = 0
    cursor = None
    for _ in range(20):
        params = {"series_ticker": SERIES, "status": "settled", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        payload = None
        for attempt in range(5):
            try:
                payload = get_json(f"{KALSHI_BASE}/markets", **params)
                break
            except HTTPError as exc:
                if exc.response is None or exc.response.status_code != 429 or attempt == 4:
                    raise
                time.sleep(2 ** attempt)
        if payload is None:
            break
        for market in payload.get("markets") or []:
            ticker = market.get("ticker")
            result = (market.get("result") or "").lower()
            if not ticker or result not in ("yes", "no"):
                continue
            before = conn.execute("SELECT result FROM results WHERE ticker = ?", (ticker,)).fetchone()
            conn.execute(
                "INSERT OR IGNORE INTO results(ticker, result, rules) VALUES (?, ?, ?)",
                (ticker, result, market.get("rules_primary") or ""),
            )
            if before is None:
                added += 1
            elif before["result"] is None:
                conn.execute(
                    "UPDATE results SET result = ? WHERE ticker = ? AND result IS NULL",
                    (result, ticker),
                )
                added += 1
        cursor = payload.get("cursor")
        if not cursor:
            break
    conn.commit()
    return added


def run_research(download_history=True):
    if download_history and not os.path.exists(FILE):
        download()
    lines = []
    if os.path.exists(FILE):
        history = pd.read_csv(FILE)
        lines = evaluate(build(history))
        pattern_lines, summary = score_patterns(history)
        lines.extend(pattern_lines)
        conn = connect()
        try:
            state = conn.execute(
                "SELECT value FROM settings WHERE key = 'model_state'"
            ).fetchone()
            if state:
                import json
                payload = json.loads(state["value"])
                payload["candle_study"] = summary
                conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES ('model_state', ?)",
                    (json.dumps(payload),),
                )
                conn.commit()
        finally:
            conn.close()
    else:
        print("No candle file yet. Run research again after the download finishes.")
    report = {"verdict": "Kalshi review did not finish"}
    conn = connect()
    try:
        try:
            added = backfill_results(conn)
            print(f"Backfilled {added} settled Kalshi windows.")
        except HTTPError as exc:
            print(f"Kalshi backfill paused: {exc}")
        lines.extend(score_snapshots(conn))
        report = review_rules(conn)
        print_review(report)
    finally:
        conn.close()
    with open("research_report.txt", "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
        handle.write(report["verdict"] + "\n")
    return report
