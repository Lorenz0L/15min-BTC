import tempfile
import unittest
from pathlib import Path

from kalshi_btc.collector import maybe_paper_trade, settle_paper
from kalshi_btc.db import connect
from kalshi_btc.stoplog import record_hold_quote, review_stop_notes, score_stop_notes, stop_note_summary


class StopNoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "stops.db")

    def tearDown(self):
        self.conn.close()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_stop_that_sells_a_later_winner_is_marked_bounced(self):
        maybe_paper_trade(self.conn, "WIN", "UP", 0.90, 0.80, 0.22)
        record_hold_quote(self.conn, "WIN", "UP", 0.78, 0.20, 6.0, ts=1)
        record_hold_quote(self.conn, "WIN", "UP", 0.60, 0.38, 4.0, ts=2)
        record_hold_quote(self.conn, "WIN", "UP", 0.92, 0.06, 1.5, ts=3)
        hold = settle_paper(self.conn, "WIN", "yes")
        notes = {
            row["stop_pct"]: row
            for row in self.conn.execute("SELECT * FROM stop_notes WHERE ticker = 'WIN'")
        }
        self.assertGreater(hold, 0)
        self.assertEqual(notes[20.0]["outcome"], "bounced")
        self.assertLess(notes[20.0]["saved"], 0)
        self.assertEqual(notes[20.0]["hold_pnl"], hold)
        still_open = self.conn.execute(
            "SELECT exit_reason, pnl FROM paper_trades WHERE ticker = 'WIN'"
        ).fetchone()
        self.assertEqual(still_open["exit_reason"], "SETTLEMENT")
        self.assertEqual(still_open["pnl"], hold)

    def test_stop_that_cuts_a_full_loss_is_marked_saved(self):
        maybe_paper_trade(self.conn, "LOSS", "DOWN", 0.20, 0.78, 0.80)
        record_hold_quote(self.conn, "LOSS", "DOWN", 0.20, 0.78, 6.0, ts=1)
        record_hold_quote(self.conn, "LOSS", "DOWN", 0.40, 0.60, 4.0, ts=2)
        record_hold_quote(self.conn, "LOSS", "DOWN", 0.10, 0.88, 1.5, ts=3)
        hold = settle_paper(self.conn, "LOSS", "yes")
        note = self.conn.execute(
            "SELECT * FROM stop_notes WHERE ticker = 'LOSS' AND stop_pct = 20"
        ).fetchone()
        self.assertLess(hold, 0)
        self.assertEqual(note["outcome"], "saved")
        self.assertGreater(note["saved"], 0)
        self.assertGreater(note["stop_pnl"], hold)

    def test_missing_hold_path_is_stored_without_inventing_a_stop(self):
        maybe_paper_trade(self.conn, "OLD", "UP", 0.90, 0.80, 0.22)
        settle_paper(self.conn, "OLD", "yes")
        note = self.conn.execute(
            "SELECT outcome, stop_pnl, path_quotes FROM stop_notes WHERE ticker = 'OLD' AND stop_pct = 20"
        ).fetchone()
        self.assertEqual(note["outcome"], "no path")
        self.assertIsNone(note["stop_pnl"])
        self.assertEqual(note["path_quotes"], 0)
        summary = stop_note_summary(self.conn)
        self.assertEqual(summary["scored"], 0)
        self.assertEqual(summary["missing_path"], 1)

    def test_review_fills_notes_for_closed_trades(self):
        maybe_paper_trade(self.conn, "HOLD", "UP", 0.90, 0.80, 0.22)
        record_hold_quote(self.conn, "HOLD", "UP", 0.79, 0.19, 5.0, ts=1)
        record_hold_quote(self.conn, "HOLD", "UP", 0.81, 0.17, 3.0, ts=2)
        settle_paper(self.conn, "HOLD", "yes")
        self.conn.execute("DELETE FROM stop_notes")
        self.conn.commit()
        self.assertEqual(review_stop_notes(self.conn), 1)
        note = self.conn.execute(
            "SELECT outcome FROM stop_notes WHERE ticker = 'HOLD' AND stop_pct = 50"
        ).fetchone()
        self.assertEqual(note["outcome"], "held")
        score_stop_notes(self.conn, "HOLD")


if __name__ == "__main__":
    unittest.main()
