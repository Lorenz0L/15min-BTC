"""Saved paper-exit settings shared by the collector and the local UI."""

from kalshi_btc import config


def _encode(value):
    return "none" if value is None else str(value)


def _decode(raw, default):
    if raw is None:
        return default
    if raw == "none":
        return None
    return float(raw)


def save_exit_settings(conn, stop_pct, take_pct, floor_on=None, floor_gap=None):
    from kalshi_btc.changelog import log_edit_if_changed

    before = load_exit_settings(conn)
    if floor_on is None:
        floor_on = config.RISING_FLOOR
    if floor_gap is None:
        floor_gap = config.FLOOR_GAP
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('stop_loss_pct', ?)",
        (_encode(stop_pct),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('take_profit_pct', ?)",
        (_encode(take_pct),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('rising_floor', ?)",
        ("1" if floor_on else "0",),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('floor_gap', ?)",
        (str(floor_gap),),
    )
    conn.commit()
    config.STOP_LOSS_PCT = stop_pct
    config.TAKE_PROFIT_PCT = take_pct
    config.RISING_FLOOR = bool(floor_on)
    config.FLOOR_GAP = float(floor_gap)
    after = (stop_pct, take_pct, bool(floor_on), float(floor_gap))
    log_edit_if_changed(
        conn,
        "exit settings",
        f"stop {before[0]}, take {before[1]}, floor {before[2]}, gap {before[3]}",
        f"stop {after[0]}, take {after[1]}, floor {after[2]}, gap {after[3]}",
    )


def load_exit_settings(conn):
    rows = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM settings")
    }
    stop_pct = _decode(rows.get("stop_loss_pct"), config.STOP_LOSS_PCT)
    take_pct = _decode(rows.get("take_profit_pct"), config.TAKE_PROFIT_PCT)
    floor_raw = rows.get("rising_floor")
    floor_on = config.RISING_FLOOR if floor_raw is None else floor_raw == "1"
    gap_raw = rows.get("floor_gap")
    floor_gap = config.FLOOR_GAP if gap_raw is None else float(gap_raw)
    return stop_pct, take_pct, floor_on, floor_gap


def apply_exit_settings(conn):
    stop_pct, take_pct, floor_on, floor_gap = load_exit_settings(conn)
    config.STOP_LOSS_PCT = stop_pct
    config.TAKE_PROFIT_PCT = take_pct
    config.RISING_FLOOR = floor_on
    config.FLOOR_GAP = floor_gap
    return stop_pct, take_pct, floor_on, floor_gap


def set_status(conn, status, detail=""):
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('collector_status', ?)",
        (status,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('collector_detail', ?)",
        (detail,),
    )
    conn.commit()


def load_status(conn):
    rows = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM settings")
    }
    return rows.get("collector_status") or "stopped", rows.get("collector_detail") or ""


def save_next_scan(conn, next_ts):
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('next_scan_ts', ?)",
        (str(next_ts),),
    )
    conn.commit()


def load_next_scan(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'next_scan_ts'"
    ).fetchone()
    if row is None:
        return None
    try:
        return float(row["value"])
    except ValueError:
        return None
