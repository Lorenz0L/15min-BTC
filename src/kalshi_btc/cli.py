"""Command-line entry point.

Places no orders and needs no API key.

  python -m kalshi_btc          # open the local panel and scanner
  python -m kalshi_btc collect  # terminal scanner
  python -m kalshi_btc once     # one scan, then exit
  python -m kalshi_btc score    # accuracy and paper P&L so far
"""

import subprocess
import sys
import time
from pathlib import Path

from kalshi_btc import config
from kalshi_btc.collector import scan_once, settle
from kalshi_btc.config import POLL_SECONDS
from kalshi_btc.db import connect
from kalshi_btc.score import score
from kalshi_btc.settings import apply_exit_settings, save_exit_settings


def ask_percent(label, default):
    """Read a percent from the user. Empty keeps the default. 'none' turns it off."""
    while True:
        shown = "off" if default is None else f"{default:g}"
        raw = input(f"{label} percent of buy-in [{shown}]: ").strip().lower()
        if raw == "":
            return default
        if raw in {"none", "off"}:
            return None
        try:
            value = float(raw)
        except ValueError:
            print("Enter a number, or none to turn this exit off.")
            continue
        if value <= 0:
            print("Enter a percent greater than 0, or none.")
            continue
        return value


def choose_exits(conn):
    print("Paper exits use a percent of the contract buy-in price.")
    print("Example: buy at 0.50 with 20 means sell at 0.40 for a stop, or 0.60 for take profit.")
    apply_exit_settings(conn)
    stop_pct = ask_percent("Stop loss", config.STOP_LOSS_PCT)
    take_pct = ask_percent("Take profit", config.TAKE_PROFIT_PCT)
    save_exit_settings(conn, stop_pct, take_pct)
    stop = "off" if stop_pct is None else f"{stop_pct:g}%"
    take = "off" if take_pct is None else f"{take_pct:g}%"
    print(f"Using stop loss {stop}, take profit {take}.")


def run_loop():
    conn = connect()
    choose_exits(conn)
    print("Collecting KXBTC15M snapshots. No orders will be placed. Ctrl+C to stop.")
    try:
        while True:
            try:
                scan_once(conn)
                settled = settle(conn)
                if settled:
                    print(f"  settled {settled} window(s)")
            except Exception as exc:
                print("Error:", exc)
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        conn.close()


def launch_ui():
    root = Path(__file__).resolve().parents[2]
    dashboard = root / "dashboard.py"
    raise SystemExit(
        subprocess.call(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(dashboard),
                "--server.address",
                "127.0.0.1",
                "--server.port",
                "8501",
            ],
            cwd=root,
        )
    )


def main(argv=None):
    argv = sys.argv if argv is None else argv
    command = argv[1] if len(argv) > 1 else "run"
    if command == "score":
        score()
        return
    if command == "once":
        conn = connect()
        try:
            scan_once(conn)
            settle(conn)
        finally:
            conn.close()
        return
    if command == "collect":
        run_loop()
        return
    if command == "run":
        launch_ui()
        return
    print("Usage: python -m kalshi_btc [collect|once|score]")
    sys.exit(2)
