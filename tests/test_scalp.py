import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kalshi_btc import config
from kalshi_btc.collector import check_hold, maybe_exit_trade, maybe_paper_trade, settle_paper
from kalshi_btc.db import connect
from kalshi_btc.scalp import (
    contracts_for_budget,
    extra_experiments,
    maybe_exit_scalps,
    maybe_reverse_scalps,
    paid_for,
    settle_scalps,
)


class ScalpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "test.db")
        self.old_stop = config.STOP_LOSS_PCT
        self.old_take = config.TAKE_PROFIT_PCT
        self.old_floor = config.RISING_FLOOR
        config.STOP_LOSS_PCT = 20.0
        config.TAKE_PROFIT_PCT = 80.0
        config.RISING_FLOOR = False

    def tearDown(self):
        config.STOP_LOSS_PCT = self.old_stop
        config.TAKE_PROFIT_PCT = self.old_take
        config.RISING_FLOOR = self.old_floor
        self.conn.close()
        self.tmp.cleanup()

    def test_each_budget_stays_within_the_dollar_limit(self):
        for budget in (3.0, 4.0, 5.0):
            count = contracts_for_budget(0.60, budget)
            paid, _fee = paid_for(0.60, count)
            self.assertGreater(count, 0)
            self.assertLessEqual(paid, budget)
            self.assertGreater(paid, budget - 0.70)

    def test_paper_buy_opens_six_scalp_tests(self):
        maybe_paper_trade(self.conn, "TEST-S1", "UP", 0.60, 0.60, 0.42)
        self.conn.commit()
        rows = self.conn.execute(
            """
            SELECT budget, target, stop_loss, paid, pnl
            FROM scalp_trades WHERE ticker = 'TEST-S1' AND style IN ('dollar', 'floor')
            ORDER BY budget, target, stop_loss
            """
        ).fetchall()
        self.assertEqual(
            [(row["budget"], row["target"], row["stop_loss"]) for row in rows],
            [
                (3.0, 1.0, 1.0),
                (4.0, 1.0, 1.0),
                (5.0, 0.0, 0.0),
                (5.0, 1.0, 1.0),
                (5.0, 1.0, 2.0),
                (5.0, 2.0, 1.0),
            ],
        )
        self.assertTrue(all(row["paid"] <= row["budget"] for row in rows))
        self.assertTrue(all(row["pnl"] is None for row in rows))
        paper = self.conn.execute(
            "SELECT price FROM paper_trades WHERE ticker = 'TEST-S1'"
        ).fetchone()
        self.assertAlmostEqual(paper["price"], 0.60)
        extra = self.conn.execute(
            "SELECT COUNT(*) FROM scalp_trades WHERE ticker = 'TEST-S1' AND style = 'extra'"
        ).fetchone()[0]
        self.assertEqual(extra, len(extra_experiments()))
        self.assertGreater(extra, 20)
        extra_paid = self.conn.execute(
            """
            SELECT paid, budget FROM scalp_trades
            WHERE ticker = 'TEST-S1' AND style = 'extra'
            """
        ).fetchall()
        self.assertTrue(all(row["paid"] <= row["budget"] for row in extra_paid))

    def test_scalp_sells_at_one_dollar_up_or_down(self):
        maybe_paper_trade(self.conn, "TEST-S2", "UP", 0.60, 0.50, 0.52)
        closed = maybe_exit_scalps(self.conn, "TEST-S2", 0.65, 0.35)
        self.conn.commit()
        five = self.conn.execute(
            """
            SELECT exit_reason, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S2' AND budget = 5 AND target = 1 AND stop_loss = 1
            """
        ).fetchone()
        self.assertEqual(five["exit_reason"], "TAKE PROFIT")
        self.assertGreaterEqual(five["pnl"], 1.0)
        self.assertTrue(closed)
        two = self.conn.execute(
            """
            SELECT pnl FROM scalp_trades
            WHERE ticker = 'TEST-S2' AND budget = 5 AND target = 2 AND stop_loss = 1
            """
        ).fetchone()
        self.assertIsNone(two["pnl"])

        maybe_exit_scalps(self.conn, "TEST-S2", 0.33, 0.67)
        self.conn.commit()
        stopped = self.conn.execute(
            """
            SELECT exit_reason, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S2' AND exit_reason = 'STOP LOSS' AND style IN ('dollar', 'floor')
            """
        ).fetchall()
        self.assertTrue(stopped)
        self.assertTrue(all(row["pnl"] <= -1.0 for row in stopped))
        extra_stopped = self.conn.execute(
            """
            SELECT COUNT(*) FROM scalp_trades
            WHERE ticker = 'TEST-S2' AND style = 'extra' AND exit_reason = 'STOP LOSS'
            """
        ).fetchone()[0]
        self.assertGreater(extra_stopped, 0)

    def test_five_dollar_test_can_aim_for_two_dollars(self):
        maybe_paper_trade(self.conn, "TEST-S6", "UP", 0.60, 0.50, 0.52)
        maybe_exit_scalps(self.conn, "TEST-S6", 0.78, 0.22)
        self.conn.commit()
        rows = {
            (row["budget"], row["target"], row["stop_loss"]): row
            for row in self.conn.execute(
                """
                SELECT budget, target, stop_loss, exit_reason, pnl
                FROM scalp_trades WHERE ticker = 'TEST-S6' AND style IN ('dollar', 'floor')
                """
            )
        }
        self.assertEqual(rows[(5.0, 1.0, 1.0)]["exit_reason"], "TAKE PROFIT")
        self.assertEqual(rows[(5.0, 2.0, 1.0)]["exit_reason"], "TAKE PROFIT")
        self.assertGreaterEqual(rows[(5.0, 2.0, 1.0)]["pnl"], 2.0)

    def test_paper_stop_does_not_use_the_scalp_rules(self):
        maybe_paper_trade(self.conn, "TEST-S3", "UP", 0.60, 0.50, 0.52)
        closed = maybe_exit_trade(self.conn, "TEST-S3", 0.40, 0.60)
        self.assertEqual(closed["reason"], "STOP LOSS")
        still_open = self.conn.execute(
            "SELECT COUNT(*) FROM scalp_trades WHERE ticker = 'TEST-S3' AND pnl IS NULL"
        ).fetchone()[0]
        main_open = self.conn.execute(
            """
            SELECT COUNT(*) FROM scalp_trades
            WHERE ticker = 'TEST-S3' AND pnl IS NULL AND style IN ('dollar', 'floor')
            """
        ).fetchone()[0]
        self.assertEqual(main_open, 6)
        self.assertGreater(still_open, 6)
        maybe_exit_scalps(self.conn, "TEST-S3", 0.40, 0.60)
        floor = self.conn.execute(
            "SELECT exit_reason FROM scalp_trades WHERE ticker = 'TEST-S3' AND style = 'floor'"
        ).fetchone()
        self.assertEqual(floor["exit_reason"], "STOP LOSS")
        dollar_open = self.conn.execute(
            """
            SELECT COUNT(*) FROM scalp_trades
            WHERE ticker = 'TEST-S3' AND style = 'dollar' AND pnl IS NULL
            """
        ).fetchone()[0]
        self.assertGreater(dollar_open, 0)

    def test_settlement_closes_open_scalp_tests(self):
        maybe_paper_trade(self.conn, "TEST-S4", "DOWN", 0.40, 0.62, 0.55)
        settle_paper(self.conn, "TEST-S4", "no")
        settle_scalps(self.conn, "TEST-S4", "no")
        self.conn.commit()
        rows = self.conn.execute(
            "SELECT pnl, exit_reason FROM scalp_trades WHERE ticker = 'TEST-S4'"
        ).fetchall()
        self.assertGreater(len(rows), 6)
        main_rows = self.conn.execute(
            "SELECT COUNT(*) FROM scalp_trades WHERE ticker = 'TEST-S4' AND style IN ('dollar', 'floor')"
        ).fetchone()[0]
        self.assertEqual(main_rows, 6)
        self.assertTrue(all(row["exit_reason"] == "SETTLEMENT" for row in rows))
        self.assertTrue(all(row["pnl"] > 0 for row in rows))

    def test_hold_check_keeps_watching_after_the_paper_trade_sold(self):
        maybe_paper_trade(self.conn, "TEST-S5", "UP", 0.60, 0.50, 0.52)
        maybe_exit_trade(self.conn, "TEST-S5", 0.40, 0.60)
        self.conn.commit()
        market = {
            "yes_bid_dollars": "0.65",
            "no_bid_dollars": "0.35",
            "yes_ask_dollars": "0.66",
            "no_ask_dollars": "0.36",
            "close_time": "2099-01-01T00:00:00Z",
        }
        book = {
            "orderbook_fp": {
                "yes_dollars": [["0.6500", "100.00"]],
                "no_dollars": [["0.3400", "100.00"]],
            }
        }
        with patch("kalshi_btc.collector.market_by_ticker", return_value=market), patch(
            "kalshi_btc.market_data.get_json", return_value=book
        ), patch("kalshi_btc.collector._reverse_context", return_value=None):
            check_hold(self.conn)
        five = self.conn.execute(
            """
            SELECT exit_reason, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S5' AND budget = 5 AND target = 1 AND stop_loss = 1
            """
        ).fetchone()
        self.assertEqual(five["exit_reason"], "TAKE PROFIT")
        self.assertGreaterEqual(five["pnl"], 1.0)
        two = self.conn.execute(
            """
            SELECT pnl FROM scalp_trades
            WHERE ticker = 'TEST-S5' AND budget = 5 AND target = 2 AND stop_loss = 1
            """
        ).fetchone()
        self.assertIsNone(two["pnl"])

    def test_five_dollar_floor_test_follows_the_paper_rising_floor(self):
        config.STOP_LOSS_PCT = 20.0
        config.TAKE_PROFIT_PCT = 20.0
        config.RISING_FLOOR = True
        config.FLOOR_GAP = 0.10
        maybe_paper_trade(self.conn, "TEST-S7", "UP", 0.60, 0.50, 0.52)
        maybe_exit_scalps(self.conn, "TEST-S7", 0.60, 0.40)
        armed = self.conn.execute(
            """
            SELECT peak_bid, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S7' AND style = 'floor'
            """
        ).fetchone()
        self.assertIsNone(armed["pnl"])
        self.assertAlmostEqual(armed["peak_bid"], 0.60)
        maybe_exit_scalps(self.conn, "TEST-S7", 0.72, 0.28)
        maybe_exit_scalps(self.conn, "TEST-S7", 0.62, 0.38)
        self.conn.commit()
        closed = self.conn.execute(
            """
            SELECT exit_reason, pnl, paid FROM scalp_trades
            WHERE ticker = 'TEST-S7' AND style = 'floor'
            """
        ).fetchone()
        self.assertEqual(closed["exit_reason"], "RISING FLOOR")
        self.assertGreater(closed["pnl"], 0)
        self.assertLessEqual(closed["paid"], 5.0)

    def test_wider_stop_stays_open_after_the_one_dollar_stop(self):
        maybe_paper_trade(self.conn, "TEST-S8", "UP", 0.60, 0.50, 0.52)
        maybe_exit_scalps(self.conn, "TEST-S8", 0.42, 0.58)
        tight = self.conn.execute(
            """
            SELECT exit_reason, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S8' AND budget = 5 AND target = 1 AND stop_loss = 1
            """
        ).fetchone()
        wide = self.conn.execute(
            """
            SELECT pnl FROM scalp_trades
            WHERE ticker = 'TEST-S8' AND budget = 5 AND target = 1 AND stop_loss = 2
            """
        ).fetchone()
        self.assertEqual(tight["exit_reason"], "STOP LOSS")
        self.assertIsNone(wide["pnl"])
        maybe_exit_scalps(self.conn, "TEST-S8", 0.28, 0.72)
        self.conn.commit()
        wide = self.conn.execute(
            """
            SELECT exit_reason, pnl FROM scalp_trades
            WHERE ticker = 'TEST-S8' AND budget = 5 AND target = 1 AND stop_loss = 2
            """
        ).fetchone()
        self.assertEqual(wide["exit_reason"], "STOP LOSS")
        self.assertLessEqual(wide["pnl"], -2.0)

    def test_hold_and_reverse_open_with_the_paper_buy(self):
        maybe_paper_trade(self.conn, "TEST-S9", "UP", 0.60, 0.50, 0.52)
        self.conn.commit()
        styles = {
            row["style"]
            for row in self.conn.execute(
                "SELECT style FROM scalp_trades WHERE ticker = 'TEST-S9'"
            )
        }
        self.assertIn("hold", styles)
        self.assertIn("reverse", styles)

    def test_ride_to_close_ignores_a_dollar_stop(self):
        maybe_paper_trade(self.conn, "TEST-S10", "UP", 0.60, 0.50, 0.52)
        maybe_exit_scalps(self.conn, "TEST-S10", 0.20, 0.80)
        hold = self.conn.execute(
            "SELECT pnl, exit_reason FROM scalp_trades WHERE ticker = 'TEST-S10' AND style = 'hold'"
        ).fetchone()
        self.assertIsNone(hold["pnl"])
        settle_scalps(self.conn, "TEST-S10", "yes")
        self.conn.commit()
        hold = self.conn.execute(
            "SELECT pnl, exit_reason FROM scalp_trades WHERE ticker = 'TEST-S10' AND style = 'hold'"
        ).fetchone()
        self.assertEqual(hold["exit_reason"], "SETTLEMENT")
        self.assertGreater(hold["pnl"], 0)

    def test_reverse_flips_only_when_the_other_side_is_confirmed(self):
        maybe_paper_trade(self.conn, "TEST-S11", "UP", 0.60, 0.50, 0.52)
        skipped = maybe_reverse_scalps(
            self.conn,
            "TEST-S11",
            0.40,
            0.60,
            0.41,
            0.61,
            {
                "p_up": 0.62,
                "chart_side": "UP",
                "pattern": "UP",
                "spot": 100_100,
                "strike": 100_000,
                "mins": 8.0,
            },
        )
        self.assertEqual(skipped, [])
        flipped = maybe_reverse_scalps(
            self.conn,
            "TEST-S11",
            0.40,
            0.60,
            0.41,
            0.61,
            {
                "p_up": 0.28,
                "chart_side": "DOWN",
                "pattern": "DOWN",
                "spot": 99_800,
                "strike": 100_000,
                "mins": 8.0,
            },
        )
        self.conn.commit()
        row = self.conn.execute(
            """
            SELECT side, reversed, pnl, banked, exit_reason
            FROM scalp_trades WHERE ticker = 'TEST-S11' AND style = 'reverse'
            """
        ).fetchone()
        self.assertEqual(len(flipped), 1)
        self.assertEqual(row["side"], "DOWN")
        self.assertEqual(row["reversed"], 1)
        self.assertIsNone(row["pnl"])
        self.assertEqual(row["exit_reason"], "REVERSE")
        self.assertLess(row["banked"], 0)
        again = maybe_reverse_scalps(
            self.conn,
            "TEST-S11",
            0.35,
            0.65,
            0.36,
            0.66,
            {
                "p_up": 0.28,
                "chart_side": "DOWN",
                "pattern": "DOWN",
                "spot": 99_800,
                "strike": 100_000,
                "mins": 7.0,
            },
        )
        self.assertEqual(again, [])


if __name__ == "__main__":
    unittest.main()
