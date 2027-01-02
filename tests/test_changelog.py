import tempfile
import unittest
from pathlib import Path

from kalshi_btc.changelog import ensure_logs, recent
from kalshi_btc.db import connect
from kalshi_btc.settings import save_exit_settings


class ChangelogTests(unittest.TestCase):
    def test_exit_edit_is_logged_only_when_it_changes(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "log.db")
        ensure_logs(conn)
        save_exit_settings(conn, None, None, False, 0.10)
        save_exit_settings(conn, None, None, False, 0.10)
        save_exit_settings(conn, 65.0, 70.0, True, 0.10)
        edits = recent(conn, "edit")
        conn.close()
        try:
            tmp.cleanup()
        except PermissionError:
            pass
        changes = [row for row in edits if row["event"] == "exit settings"]
        self.assertEqual(len(changes), 2)
        self.assertIn("65.0", changes[0]["detail"])


if __name__ == "__main__":
    unittest.main()
