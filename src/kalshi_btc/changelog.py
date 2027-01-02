"""Keep a change log, rule log, and edit log for the paper desk."""

from datetime import datetime, timezone

from kalshi_btc import config


def write_log(conn, kind, event, detail, ts=None):
    conn.execute(
        "INSERT INTO desk_log(ts, kind, event, detail) VALUES (?, ?, ?, ?)",
        (
            datetime.now(timezone.utc).timestamp() if ts is None else float(ts),
            kind,
            event,
            detail,
        ),
    )
    conn.commit()


def _has_event(conn, kind, event, detail):
    row = conn.execute(
        """
        SELECT id FROM desk_log
        WHERE kind = ? AND event = ? AND detail = ?
        LIMIT 1
        """,
        (kind, event, detail),
    ).fetchone()
    return row is not None


def current_rules():
    return (
        "Main buy goes for the highest win rate while still buying in most windows. "
        "BTC must be on that side of the target. "
        f"No buy pays more than {config.MAX_BUY_ASK:.2f}. "
        f"Paper buy-in is ${config.PAPER_BUY_IN:.0f}, or ${config.PAPER_STREAK_BUY_IN:.0f} "
        f"after {config.PAPER_STREAK_LOSSES} losses in a row. "
        f"Safety gates: fresh quotes, spread at most {config.MAX_SPREAD:.2f}, "
        f"enough size for the buy when known, one trade per window, "
        f"paper daily loss limit ${config.PAPER_DAILY_LOSS:.2f}, "
        f"window {config.MIN_MINUTES_LEFT:g} to {config.MAX_MINUTES_LEFT:g} minutes left. "
        "Safety gates cannot be outvoted. Calculated reverse stays a separate Extra-tab mode. "
        "Skipped windows still record the favored pick and score it after settlement. "
        "The default buys when the model gives at least 80% and the ask is 88 to 95 cents. "
        "Nearby rules stay under test. One goes live when it buys in at least half of the scored windows and beats the default win rate by 2 points. "
        "A vote rule can block a main buy, and it goes live only after later closed trades are profitable, ranked by win rate first. "
        "Paper trades still hold to settlement. Hold prices are stored so a later stop can be scored without selling. "
        "When the main rule skips, separate training buys can still open in their own book. "
        "Closed Kalshi windows are skipped until the next market opens."
    )


def ensure_logs(conn):
    """Record the known history once, without inventing missing edits."""
    seeded = conn.execute(
        "SELECT value FROM settings WHERE key = 'desk_log_seeded'"
    ).fetchone()
    if seeded or conn.execute("SELECT id FROM desk_log LIMIT 1").fetchone():
        if not seeded:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('desk_log_seeded', '1')"
            )
            conn.commit()
        note_buy_rule(conn)
        return
    commits = (
        (1798492435, "1e1d37f", "Add collector, baseline model, tests, and local dashboard"),
        (1798493130, "8b7db3f", "Let the dashboard and launcher find the package from the repo root"),
        (1798499688, "d1407d5", "Add paper exits, chart-based signals, and a compact live panel"),
        (1798521891, "40ebd91", "Improve dashboard and trading logic"),
        (1798598301, "1ed599f", "Save the paper desk, scalp tests, and dashboard as v2"),
        (1798598301, "f253027", "Add cryptography and numpy so GitHub tests can install the bot"),
    )
    for stamp, commit, message in commits:
        write_log(conn, "change", "git " + commit, message, ts=stamp)
    write_log(
        conn,
        "change",
        "v3 local",
        "v3 is running locally and is not committed. Live buys use the price test and safety gates.",
    )
    write_log(conn, "rule", "current rules", current_rules())
    rows = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM settings")
    }
    stop = rows.get("stop_loss_pct", "unknown")
    take = rows.get("take_profit_pct", "unknown")
    floor = rows.get("rising_floor", "unknown")
    write_log(
        conn,
        "edit",
        "current exits",
        f"stop {stop}, take {take}, rising floor {floor}",
    )
    epoch = rows.get("eval_epoch")
    if epoch:
        write_log(
            conn,
            "edit",
            "v3 evaluation reset",
            "Today P&L and scalp totals start at this time. Older paper and scalp rows were archived.",
            ts=float(epoch),
        )
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('desk_log_seeded', '1')"
    )
    conn.commit()
    note_buy_rule(conn)


def note_buy_rule(conn):
    """Record the live buy rule when it changes."""
    text = current_rules()
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'buy_rule'"
    ).fetchone()
    if row is not None and row["value"] == text:
        return
    if _has_event(conn, "rule", "buy rule", text):
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES ('buy_rule', ?)",
            (text,),
        )
        conn.commit()
        return
    write_log(conn, "rule", "buy rule", text)
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('buy_rule', ?)",
        (text,),
    )
    conn.commit()


def log_edit_if_changed(conn, event, before, after):
    if before == after:
        return
    write_log(conn, "edit", event, f"{before} -> {after}")


def log_rule_if_changed(conn, event, before, after):
    if before == after:
        return
    write_log(conn, "rule", event, f"{before} -> {after}")


def log_change_if_changed(conn, event, before, after):
    if before == after:
        return
    write_log(conn, "change", event, f"{before} -> {after}")


def recent(conn, kind, limit=40):
    return conn.execute(
        """
        SELECT ts, event, detail FROM desk_log
        WHERE kind = ?
        ORDER BY ts DESC, id DESC
        LIMIT ?
        """,
        (kind, limit),
    ).fetchall()
