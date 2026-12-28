"""Command-line entry point.

Places no orders and needs no API key.

  python -m kalshi_btc          # keep scanning
  python -m kalshi_btc once     # one scan, then exit
  python -m kalshi_btc score    # accuracy and paper P&L so far
"""

import sys
import time

from kalshi_btc.collector import scan_once, settle
from kalshi_btc.config import POLL_SECONDS
from kalshi_btc.db import connect
from kalshi_btc.score import score


def run_loop():
    conn = connect()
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
    if command == "run":
        run_loop()
        return
    print("Usage: python -m kalshi_btc [once|score]")
    sys.exit(2)
