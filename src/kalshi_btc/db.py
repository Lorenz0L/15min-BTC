"""SQLite storage. The database file stays on this computer and is gitignored."""

import sqlite3

from kalshi_btc.config import DB_PATH


def connect(path=DB_PATH):
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY,
            ts REAL NOT NULL,
            ticker TEXT NOT NULL,
            spot REAL,
            strike REAL,
            mins_left REAL,
            sigma REAL,
            yes_bid REAL,
            yes_ask REAL,
            no_bid REAL,
            no_ask REAL,
            p_up REAL,
            signal TEXT,
            edge REAL
        );
        CREATE INDEX IF NOT EXISTS snapshots_ticker ON snapshots(ticker);

        CREATE TABLE IF NOT EXISTS results (
            ticker TEXT PRIMARY KEY,
            result TEXT,
            rules TEXT,
            expiration_value REAL,
            settled_ts REAL
        );

        CREATE TABLE IF NOT EXISTS paper_trades (
            ticker TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'local',
            mode TEXT NOT NULL DEFAULT 'paper',
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            price REAL NOT NULL,
            fee REAL NOT NULL,
            p_side REAL,
            result TEXT,
            pnl REAL,
            exit_price REAL,
            exit_fee REAL,
            exit_reason TEXT,
            exit_ts REAL
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """
    )
    snapshot_columns = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)")}
    if "chart_side" not in snapshot_columns:
        conn.execute("ALTER TABLE snapshots ADD COLUMN chart_side TEXT")
    if "pattern" not in snapshot_columns:
        conn.execute("ALTER TABLE snapshots ADD COLUMN pattern TEXT")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    for name, decl in (
        ("exit_price", "REAL"),
        ("exit_fee", "REAL"),
        ("exit_reason", "TEXT"),
        ("exit_ts", "REAL"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE paper_trades ADD COLUMN {name} {decl}")
    return conn
