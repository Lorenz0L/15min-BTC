import json
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from kalshi_btc import panel, shadow
from kalshi_btc.backup import daily_backup
from kalshi_btc.db import connect
from kalshi_btc.gates import safe_signal
from kalshi_btc.panel import buy_checks, score_report, today_stats
from kalshi_btc.shadow import buy_limits


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.conn = connect(self.folder / "panel.db")

    def tearDown(self):
        self.conn.close()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def snapshot(self, ticker, ts):
        self.conn.execute(
            "INSERT INTO snapshots(ts, ticker, mins_left, p_up) VALUES (?, ?, 8, 0.6)", (ts, ticker)
        )

    def trade(self, ticker, ts, pnl):
        self.conn.execute(
            "INSERT INTO paper_trades(ticker, ts, side, price, fee, pnl) VALUES (?, ?, 'UP', 0.9, 0.01, ?)",
            (ticker, ts, pnl),
        )

    def test_today_stats_measure_the_goal(self):
        now = time.time()
        for index in range(4):
            self.snapshot(f"W{index}", now + index)
            self.snapshot(f"W{index}", now + index + 0.5)
        self.trade("W0", now, -4.5)
        self.trade("W1", now + 1, 0.4)
        self.trade("W2", now + 2, 0.4)
        self.trade("OLD", now - 3 * 86400, 0.4)
        stats = today_stats(self.conn)
        self.assertEqual((stats["wins"], stats["closed"]), (2, 3))
        self.assertEqual((stats["traded"], stats["windows"]), (3, 4))
        self.assertEqual(stats["streak"], 2)
        self.assertAlmostEqual(stats["stop_used"], 3.7)

    def test_empty_desk_has_no_rates(self):
        stats = today_stats(self.conn)
        self.assertIsNone(stats["win_rate"])
        self.assertIsNone(stats["traded_share"])
        self.assertEqual(stats["streak"], 0)

    def view(self, rule, p_up, ask, mins=8):
        snap = {
            "ticker": "W1", "p_up": p_up, "yes_ask": ask, "no_ask": 0.10,
            "spot": 100_400, "strike": 100_000, "mins_left": mins,
        }
        entry = buy_limits(rule, mins, p_up, ask, 0.10, 100_400, 100_000)
        return {"snapshot": snap, "entry_rule": entry}

    def test_checks_agree_with_the_buy_rule(self):
        for rule in ("agree88", "safe90", "ask88", "sure95_trend80"):
            for p_up in (0.55, 0.79, 0.80, 0.91, 0.97):
                for ask in (0.50, 0.80, 0.88, 0.90, 0.95, 0.97):
                    view = self.view(rule, p_up, ask)
                    entry = view["entry_rule"]
                    side, _edge = safe_signal(
                        p_up, ask, 0.10, 100_400, 100_000, 8,
                        margin=entry["margin"],
                        min_chance=entry["chance"],
                        max_mins=entry["max_mins"],
                        max_ask=entry["max_ask"],
                        require_edge=entry["require_edge"],
                        min_ask=entry["min_ask"],
                    )
                    passed = all(ok for _name, ok, _detail in buy_checks(self.conn, view))
                    self.assertEqual(passed, side == "UP", (rule, p_up, ask))

    def test_checks_show_a_gate_the_scanner_failed(self):
        self.conn.execute(
            "INSERT INTO decision_log(ts, ticker, gates) VALUES (1, 'W1', ?)",
            (json.dumps({"spread": True, "daily_loss": False, "size": True}),),
        )
        failed = [name for name, ok, _ in buy_checks(self.conn, self.view("agree88", 0.9, 0.9)) if not ok]
        self.assertEqual(failed, ["Daily stop"])

    def test_checks_hide_while_holding(self):
        view = self.view("agree88", 0.9, 0.9)
        view["holding"] = {"side": "UP"}
        self.assertEqual(buy_checks(self.conn, view), [])

    def test_scores_rerun_only_after_a_window_settles(self):
        with mock.patch.object(panel, "score_shadow_since", return_value={}) as scored:
            score_report(self.conn)
            score_report(self.conn)
            self.assertEqual(scored.call_count, 1)
            self.conn.execute("INSERT INTO results(ticker, result, settled_ts) VALUES ('W1', 'yes', 1)")
            score_report(self.conn)
            self.assertEqual(scored.call_count, 2)

    def test_scanner_reviews_rules_only_after_a_window_settles(self):
        with mock.patch.object(shadow, "review_shadow") as review:
            key = shadow.review_if_settled(self.conn, None)
            key = shadow.review_if_settled(self.conn, key)
            self.assertEqual(review.call_count, 1)
            self.conn.execute("INSERT INTO results(ticker, result, settled_ts) VALUES ('W1', 'yes', 1)")
            shadow.review_if_settled(self.conn, key)
            self.assertEqual(review.call_count, 2)

    def test_backup_runs_once_a_day_and_keeps_other_files(self):
        self.snapshot("W1", 1)
        self.conn.commit()
        folder = self.folder / "backups"
        day = date(2027, 1, 1)
        saved = daily_backup(self.conn, folder, today=day, keep=2)
        self.assertIsNone(daily_backup(self.conn, folder, today=day, keep=2))
        copy = connect(saved)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)
        copy.close()
        (folder / "my own copy.db").write_text("keep")
        for offset in (1, 2):
            daily_backup(self.conn, folder, today=day + timedelta(days=offset), keep=2)
        names = sorted(path.name for path in folder.iterdir())
        self.assertEqual(names, ["btc15m-2027-01-02.db", "btc15m-2027-01-03.db", "my own copy.db"])


if __name__ == "__main__":
    unittest.main()
