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


def save_exit_settings(conn, stop_pct, take_pct):
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('stop_loss_pct', ?)",
        (_encode(stop_pct),),
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('take_profit_pct', ?)",
        (_encode(take_pct),),
    )
    conn.commit()
    config.STOP_LOSS_PCT = stop_pct
    config.TAKE_PROFIT_PCT = take_pct


def load_exit_settings(conn):
    rows = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM settings")
    }
    stop_pct = _decode(rows.get("stop_loss_pct"), config.STOP_LOSS_PCT)
    take_pct = _decode(rows.get("take_profit_pct"), config.TAKE_PROFIT_PCT)
    return stop_pct, take_pct


def apply_exit_settings(conn):
    stop_pct, take_pct = load_exit_settings(conn)
    config.STOP_LOSS_PCT = stop_pct
    config.TAKE_PROFIT_PCT = take_pct
    return stop_pct, take_pct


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
