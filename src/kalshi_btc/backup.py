"""Keep one copy of the database per day, next to it in `backups/`."""

import re
import sqlite3
from datetime import date
from pathlib import Path

KEEP_DAYS = 7
NAME = re.compile(r"^btc15m-\d{4}-\d{2}-\d{2}\.db$")


def daily_backup(conn, folder, today=None, keep=KEEP_DAYS):
    """Copy the open database once a day. Returns the new file, or None."""
    folder = Path(folder)
    target = folder / f"btc15m-{(today or date.today()).isoformat()}.db"
    if target.exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    # Finish the copy under another name, so a crash cannot leave half a backup.
    partial = folder / "partial.db"
    partial.unlink(missing_ok=True)
    copy = sqlite3.connect(partial)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    partial.replace(target)
    # Dates in the name sort in order. Files with any other name are left alone.
    ours = sorted(path for path in folder.iterdir() if NAME.match(path.name))
    for old in ours[:-keep]:
        old.unlink()
    return target
