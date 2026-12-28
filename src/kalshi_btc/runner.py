"""Background scanner used by the local panel.

Streamlit reruns the page script, so the thread handle lives here instead of
in dashboard.py.
"""

import threading
import time
from pathlib import Path

from kalshi_btc.collector import scan_once, settle
from kalshi_btc.config import POLL_SECONDS
from kalshi_btc.db import connect
from kalshi_btc.settings import load_status, set_status


def _heartbeat_fresh(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'collector_heartbeat'"
    ).fetchone()
    if row is None:
        return False
    try:
        return (time.time() - float(row["value"])) < (POLL_SECONDS + 15)
    except ValueError:
        return False


def _beat(conn):
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('collector_heartbeat', ?)",
        (str(time.time()),),
    )
    conn.commit()

ROOT = Path(__file__).resolve().parents[2]
_LOCK = threading.Lock()
_THREAD = None
_STOP = None


def running():
    return _THREAD is not None and _THREAD.is_alive()


def start():
    global _THREAD, _STOP
    with _LOCK:
        conn = connect(ROOT / "btc15m.db")
        fresh = _heartbeat_fresh(conn)
        conn.close()
        if running() or fresh:
            return
        stop = threading.Event()

        def loop():
            conn = connect(ROOT / "btc15m.db")
            set_status(conn, "running")
            _beat(conn)
            try:
                while not stop.is_set():
                    status, _detail = load_status(conn)
                    if status != "running":
                        break
                    try:
                        scan_once(conn)
                        settle(conn)
                        set_status(conn, "running")
                        _beat(conn)
                    except Exception as exc:
                        set_status(conn, "error", str(exc))
                    stop.wait(POLL_SECONDS)
            finally:
                set_status(conn, "stopped")
                conn.close()

        thread = threading.Thread(target=loop, daemon=True, name="kalshi-collector")
        _STOP = stop
        _THREAD = thread
        conn = connect(ROOT / "btc15m.db")
        set_status(conn, "running")
        conn.close()
        thread.start()


def stop():
    global _THREAD, _STOP
    with _LOCK:
        if _STOP is not None:
            _STOP.set()
        conn = connect(ROOT / "btc15m.db")
        set_status(conn, "stopped")
        conn.close()
