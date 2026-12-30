"""Background scanner used by the local panel.

Streamlit reruns the page script, so the thread handle lives here instead of
in dashboard.py.
"""

import os
import threading
import time
from pathlib import Path

from kalshi_btc import broker
from kalshi_btc.collector import check_hold, open_any_paper_trade, scan_once, settle
from kalshi_btc.scalp import open_scalp_trades
from kalshi_btc.config import HOLD_POLL_SECONDS, POLL_SECONDS
from kalshi_btc.db import connect
from kalshi_btc.settings import load_status, save_next_scan, set_status
from kalshi_btc.train import maybe_retrain, retrain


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
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('collector_pid', ?)",
        (str(os.getpid()),),
    )
    conn.commit()


def heartbeat_fresh(conn):
    return _heartbeat_fresh(conn)


def collector_alive(conn):
    return _heartbeat_fresh(conn) and _owner_alive(conn)


def _owner_alive(conn):
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'collector_pid'"
    ).fetchone()
    if row is None:
        return False
    try:
        pid = int(row["value"])
    except ValueError:
        return False
    if pid == os.getpid():
        return running()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True

ROOT = Path(__file__).resolve().parents[2]
_LOCK = threading.Lock()
_THREAD = None
_STOP = None


def running():
    return _THREAD is not None and _THREAD.is_alive()


def position_open(conn):
    """True while a paper trade or a real Kalshi trade is still held."""
    if open_any_paper_trade(conn) is not None:
        return True
    if open_scalp_trades(conn):
        return True
    return broker.open_live_trade(conn, broker.load_broker(conn)["env"]) is not None


def start():
    global _THREAD, _STOP
    with _LOCK:
        conn = connect(ROOT / "btc15m.db")
        fresh = _heartbeat_fresh(conn) and _owner_alive(conn)
        conn.close()
        if running() or fresh:
            return
        stop = threading.Event()

        def loop():
            conn = connect(ROOT / "btc15m.db")
            set_status(conn, "running")
            _beat(conn)
            retrain(conn)
            try:
                while not stop.is_set():
                    status, _detail = load_status(conn)
                    if status == "stopped":
                        break
                    holding = position_open(conn)
                    wait_for = HOLD_POLL_SECONDS if holding else POLL_SECONDS
                    try:
                        set_status(conn, "scanning")
                        _beat(conn)
                        if holding:
                            check_hold(conn)
                            settle(conn)
                        else:
                            scan_once(conn)
                            maybe_retrain(conn, settle(conn))
                        set_status(conn, "waiting")
                        _beat(conn)
                    except Exception as exc:
                        set_status(conn, "error", str(exc))
                    if position_open(conn):
                        wait_for = HOLD_POLL_SECONDS
                    save_next_scan(conn, time.time() + wait_for)
                    stop.wait(wait_for)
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
