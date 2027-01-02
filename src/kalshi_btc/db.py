"""SQLite storage. The database file stays on this computer and is gitignored."""

import sqlite3
import time

from kalshi_btc.config import DB_PATH


def load_epoch(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'eval_epoch'"
    ).fetchone()
    if row is None or row["value"] in (None, ""):
        return None
    return float(row["value"])


def load_score_epoch(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'score_epoch'"
    ).fetchone()
    if row is None or row["value"] in (None, ""):
        return None
    return float(row["value"])


def save_score_epoch(conn, stamp=None):
    stamp = time.time() if stamp is None else float(stamp)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('score_epoch', ?)",
        (str(stamp),),
    )
    conn.commit()
    from kalshi_btc.changelog import write_log

    write_log(
        conn,
        "edit",
        "v3 score section",
        "v3 scores start from this time. Earlier scores stay on the Score tab.",
        ts=stamp,
    )
    return stamp


def save_epoch(conn, stamp=None):
    stamp = time.time() if stamp is None else float(stamp)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('eval_epoch', ?)",
        (str(stamp),),
    )
    conn.commit()
    from kalshi_btc.changelog import write_log

    write_log(
        conn,
        "edit",
        "evaluation reset",
        "Today P&L and scalp totals start from this time. Older rows stay stored.",
        ts=stamp,
    )
    return stamp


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

        -- Latest price for a held trade, kept apart so recorded snapshots stay intact.
        CREATE TABLE IF NOT EXISTS live_quotes (
            ticker TEXT PRIMARY KEY,
            ts REAL NOT NULL,
            mins_left REAL,
            yes_bid REAL,
            yes_ask REAL,
            no_bid REAL,
            no_ask REAL
        );

        CREATE TABLE IF NOT EXISTS live_trades (
            env TEXT NOT NULL,
            ticker TEXT NOT NULL,
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            count INTEGER NOT NULL,
            price REAL NOT NULL,
            fee REAL NOT NULL,
            order_id TEXT,
            exit_ts REAL,
            exit_price REAL,
            exit_fee REAL,
            exit_reason TEXT,
            result TEXT,
            pnl REAL,
            PRIMARY KEY (env, ticker)
        );

        CREATE TABLE IF NOT EXISTS live_log (
            id INTEGER PRIMARY KEY,
            ts REAL NOT NULL,
            env TEXT NOT NULL,
            ticker TEXT,
            event TEXT NOT NULL,
            detail TEXT
        );

        CREATE TABLE IF NOT EXISTS paper_log (
            id INTEGER PRIMARY KEY,
            ts REAL NOT NULL,
            ticker TEXT,
            event TEXT NOT NULL,
            detail TEXT
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS decision_log (
            id INTEGER PRIMARY KEY,
            ts REAL NOT NULL,
            ticker TEXT,
            p_up REAL,
            yes_ask REAL,
            no_ask REAL,
            signal TEXT,
            edge REAL,
            gates TEXT,
            bought INTEGER NOT NULL DEFAULT 0,
            votes TEXT
        );

        CREATE TABLE IF NOT EXISTS desk_log (
            id INTEGER PRIMARY KEY,
            ts REAL NOT NULL,
            kind TEXT NOT NULL,
            event TEXT NOT NULL,
            detail TEXT
        );

        CREATE TABLE IF NOT EXISTS shadow_windows (
            ticker TEXT PRIMARY KEY,
            ts REAL NOT NULL,
            first_side TEXT,
            first_chance REAL,
            first_ask REAL,
            first_mins REAL,
            best_side TEXT,
            best_chance REAL,
            best_ask REAL,
            best_mins REAL,
            best_edge REAL,
            live_side TEXT,
            live_ask REAL,
            live_chance REAL,
            skip_reason TEXT,
            result TEXT,
            best_pnl REAL,
            live_pnl REAL,
            why TEXT,
            entry_side TEXT,
            entry_ask REAL,
            entry_chance REAL,
            entry_mins REAL,
            entry_edge REAL,
            entry_pnl REAL,
            miss_side TEXT,
            miss_ask REAL,
            miss_chance REAL,
            miss_mins REAL,
            miss_edge REAL,
            miss_pnl REAL
        );

        CREATE TABLE IF NOT EXISTS explore_trades (
            ticker TEXT NOT NULL,
            rule TEXT NOT NULL,
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            price REAL NOT NULL,
            fee REAL NOT NULL,
            contracts INTEGER NOT NULL,
            budget REAL NOT NULL,
            p_side REAL,
            result TEXT,
            pnl REAL,
            PRIMARY KEY (ticker, rule)
        );

        CREATE TABLE IF NOT EXISTS hold_quotes (
            id INTEGER PRIMARY KEY,
            ticker TEXT NOT NULL,
            ts REAL NOT NULL,
            mins_left REAL,
            bid REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS hold_quotes_ticker ON hold_quotes(ticker, ts);

        CREATE TABLE IF NOT EXISTS stop_notes (
            ticker TEXT NOT NULL,
            stop_pct REAL NOT NULL,
            stop_price REAL,
            path_quotes INTEGER NOT NULL DEFAULT 0,
            low_bid REAL,
            hit INTEGER,
            hit_ts REAL,
            hit_bid REAL,
            stop_pnl REAL,
            hold_pnl REAL,
            outcome TEXT,
            saved REAL,
            PRIMARY KEY (ticker, stop_pct)
        );

        CREATE TABLE IF NOT EXISTS trade_reviews (
            ticker TEXT PRIMARY KEY,
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            pnl REAL NOT NULL,
            exit_reason TEXT,
            result TEXT,
            won INTEGER,
            votes TEXT,
            why TEXT,
            mins_left REAL
        );

        CREATE TABLE IF NOT EXISTS scalp_trades (
            ticker TEXT NOT NULL,
            budget REAL NOT NULL,
            target REAL NOT NULL DEFAULT 1,
            stop_loss REAL NOT NULL DEFAULT 1,
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            count INTEGER NOT NULL,
            price REAL NOT NULL,
            fee REAL NOT NULL,
            paid REAL NOT NULL,
            take_price REAL,
            stop_price REAL,
            exit_price REAL,
            exit_fee REAL,
            exit_reason TEXT,
            exit_ts REAL,
            result TEXT,
            pnl REAL,
            style TEXT NOT NULL DEFAULT 'dollar',
            peak_bid REAL,
            banked REAL NOT NULL DEFAULT 0,
            reversed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (ticker, budget, target, stop_loss)
        );
        """
    )
    snapshot_columns = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)")}
    if "chart_side" not in snapshot_columns:
        conn.execute("ALTER TABLE snapshots ADD COLUMN chart_side TEXT")
    if "pattern" not in snapshot_columns:
        conn.execute("ALTER TABLE snapshots ADD COLUMN pattern TEXT")
    for name, decl in (
        ("body", "REAL"),
        ("upper_wick", "REAL"),
        ("lower_wick", "REAL"),
        ("trend", "TEXT"),
        ("candle_pattern", "TEXT"),
    ):
        if name not in snapshot_columns:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {name} {decl}")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    for name, decl in (
        ("exit_price", "REAL"),
        ("exit_fee", "REAL"),
        ("exit_reason", "TEXT"),
        ("exit_ts", "REAL"),
        ("peak_bid", "REAL"),
        ("votes", "TEXT"),
        ("contracts", "INTEGER"),
        ("budget", "REAL"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE paper_trades ADD COLUMN {name} {decl}")
    decision_columns = {row[1] for row in conn.execute("PRAGMA table_info(decision_log)")}
    if "votes" not in decision_columns:
        conn.execute("ALTER TABLE decision_log ADD COLUMN votes TEXT")
    review_columns = {row[1] for row in conn.execute("PRAGMA table_info(trade_reviews)")}
    if "mins_left" not in review_columns:
        conn.execute("ALTER TABLE trade_reviews ADD COLUMN mins_left REAL")
    live_columns = {row[1] for row in conn.execute("PRAGMA table_info(live_trades)")}
    if "peak_bid" not in live_columns:
        conn.execute("ALTER TABLE live_trades ADD COLUMN peak_bid REAL")
    shadow_columns = {row[1] for row in conn.execute("PRAGMA table_info(shadow_windows)")}
    for name, decl in (
        ("entry_side", "TEXT"),
        ("entry_ask", "REAL"),
        ("entry_chance", "REAL"),
        ("entry_mins", "REAL"),
        ("entry_edge", "REAL"),
        ("entry_pnl", "REAL"),
        ("miss_side", "TEXT"),
        ("miss_ask", "REAL"),
        ("miss_chance", "REAL"),
        ("miss_mins", "REAL"),
        ("miss_edge", "REAL"),
        ("miss_pnl", "REAL"),
    ):
        if name not in shadow_columns:
            conn.execute(f"ALTER TABLE shadow_windows ADD COLUMN {name} {decl}")
    _migrate_scalp_trades(conn)
    return conn


def _scalp_ready(conn):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(scalp_trades)")}
    pk = [row[1] for row in conn.execute("PRAGMA table_info(scalp_trades)") if row[5]]
    return (
        "target" in columns
        and "stop_loss" in columns
        and pk == ["ticker", "budget", "target", "stop_loss"]
    )


def _copy_scalp_rows(conn, source):
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({source})")}
    target_expr = "target" if "target" in columns else "1"
    stop_expr = "stop_loss" if "stop_loss" in columns else "1"
    style_expr = "style" if "style" in columns else "'dollar'"
    peak_expr = "peak_bid" if "peak_bid" in columns else "NULL"
    banked_expr = "banked" if "banked" in columns else "0"
    reversed_expr = "reversed" if "reversed" in columns else "0"
    conn.execute(
        f"""
        INSERT OR IGNORE INTO scalp_trades(
            ticker, budget, target, stop_loss, ts, side, count, price, fee, paid,
            take_price, stop_price, exit_price, exit_fee, exit_reason, exit_ts, result, pnl,
            style, peak_bid, banked, reversed
        )
        SELECT
            ticker, budget, {target_expr}, {stop_expr}, ts, side, count, price, fee, paid,
            take_price, stop_price, exit_price, exit_fee, exit_reason, exit_ts, result, pnl,
            {style_expr}, {peak_expr}, {banked_expr}, {reversed_expr}
        FROM {source}
        """
    )


def _migrate_scalp_trades(conn):
    """Keep every scalp row, and allow two $5 tests that use different stops."""
    leftover = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'scalp_trades_old'"
    ).fetchone()
    if _scalp_ready(conn):
        leftover = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'scalp_trades_old'"
        ).fetchone()
        if leftover:
            _copy_scalp_rows(conn, "scalp_trades_old")
            old_count = conn.execute("SELECT COUNT(*) FROM scalp_trades_old").fetchone()[0]
            new_count = conn.execute("SELECT COUNT(*) FROM scalp_trades").fetchone()[0]
            if new_count >= old_count:
                conn.execute("DROP TABLE IF EXISTS scalp_trades_old")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(scalp_trades)")}
        if "style" not in columns:
            conn.execute("ALTER TABLE scalp_trades ADD COLUMN style TEXT NOT NULL DEFAULT 'dollar'")
        if "peak_bid" not in columns:
            conn.execute("ALTER TABLE scalp_trades ADD COLUMN peak_bid REAL")
        if "banked" not in columns:
            conn.execute("ALTER TABLE scalp_trades ADD COLUMN banked REAL NOT NULL DEFAULT 0")
        if "reversed" not in columns:
            conn.execute("ALTER TABLE scalp_trades ADD COLUMN reversed INTEGER NOT NULL DEFAULT 0")
        return

    columns = {row[1] for row in conn.execute("PRAGMA table_info(scalp_trades)")}
    if not columns:
        return
    if leftover:
        # A previous migration already saved the rows. Finish copying them.
        conn.execute("DROP TABLE scalp_trades")
    else:
        conn.execute("ALTER TABLE scalp_trades RENAME TO scalp_trades_old")
    conn.execute(
        """
        CREATE TABLE scalp_trades (
            ticker TEXT NOT NULL,
            budget REAL NOT NULL,
            target REAL NOT NULL DEFAULT 1,
            stop_loss REAL NOT NULL DEFAULT 1,
            ts REAL NOT NULL,
            side TEXT NOT NULL,
            count INTEGER NOT NULL,
            price REAL NOT NULL,
            fee REAL NOT NULL,
            paid REAL NOT NULL,
            take_price REAL,
            stop_price REAL,
            exit_price REAL,
            exit_fee REAL,
            exit_reason TEXT,
            exit_ts REAL,
            result TEXT,
            pnl REAL,
            style TEXT NOT NULL DEFAULT 'dollar',
            peak_bid REAL,
            banked REAL NOT NULL DEFAULT 0,
            reversed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (ticker, budget, target, stop_loss)
        )
        """
    )
    _copy_scalp_rows(conn, "scalp_trades_old")
    old_count = conn.execute("SELECT COUNT(*) FROM scalp_trades_old").fetchone()[0]
    new_count = conn.execute("SELECT COUNT(*) FROM scalp_trades").fetchone()[0]
    if new_count >= old_count:
        conn.execute("DROP TABLE scalp_trades_old")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(scalp_trades)")}
    if "banked" not in columns:
        conn.execute("ALTER TABLE scalp_trades ADD COLUMN banked REAL NOT NULL DEFAULT 0")
    if "reversed" not in columns:
        conn.execute("ALTER TABLE scalp_trades ADD COLUMN reversed INTEGER NOT NULL DEFAULT 0")
