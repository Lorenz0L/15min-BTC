import tempfile
import unittest
from pathlib import Path

from kalshi_btc.collector import maybe_paper_trade
from kalshi_btc.db import connect
from kalshi_btc.explore import explore_summary, maybe_explore_buys, settle_explore


GATES = {
    "fresh": True,
    "spread": True,
    "window": True,
    "daily_loss": True,
    "ok": True,
}


class ExploreBuyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "explore.db")

    def tearDown(self):
        self.conn.close()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_explore_buy_opens_when_the_main_rule_skips(self):
        opened = maybe_explore_buys(
            self.conn,
            "W1",
            {"p_up": 0.86, "spot": 100_200, "strike": 100_000, "mins_left": 6},
            {"yes_ask": 0.78, "no_ask": 0.24, "yes_ask_size": 20, "no_ask_size": 20},
            GATES,
        )
        self.conn.commit()
        rules = {item["rule"] for item in opened}
        self.assertIn("ask88", rules)
        self.assertIn("safe80", rules)
        self.assertNotIn("early95", rules)
        main = self.conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]
        self.assertEqual(main, 0)
        summary = explore_summary(self.conn)
        self.assertGreater(summary["open"], 0)

    def test_explore_stays_out_after_a_main_buy(self):
        maybe_paper_trade(self.conn, "W2", "UP", 0.96, 0.80, 0.22)
        opened = maybe_explore_buys(
            self.conn,
            "W2",
            {"p_up": 0.96, "spot": 100_400, "strike": 100_000, "mins_left": 6},
            {"yes_ask": 0.78, "no_ask": 0.24, "yes_ask_size": 20, "no_ask_size": 20},
            GATES,
        )
        self.assertEqual(opened, [])

    def test_explore_holds_to_settlement_and_stays_off_main_pnl(self):
        maybe_explore_buys(
            self.conn,
            "W3",
            {"p_up": 0.86, "spot": 100_200, "strike": 100_000, "mins_left": 6},
            {"yes_ask": 0.78, "no_ask": 0.24, "yes_ask_size": 20, "no_ask_size": 20},
            GATES,
        )
        closed = settle_explore(self.conn, "W3", "yes")
        self.conn.commit()
        self.assertTrue(closed)
        self.assertTrue(all(item["pnl"] > 0 for item in closed))
        main = self.conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM paper_trades"
        ).fetchone()[0]
        self.assertEqual(main, 0)
        summary = explore_summary(self.conn)
        self.assertGreater(summary["closed"], 0)
        self.assertEqual(summary["open"], 0)


if __name__ == "__main__":
    unittest.main()
