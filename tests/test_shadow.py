import tempfile
import unittest
from pathlib import Path

from kalshi_btc.db import connect
from kalshi_btc.gates import safe_signal
from kalshi_btc.shadow import ENTRY_RULES, buy_limits, pick_entry_rule, record_shadow, review_shadow, scan_limits, settle_shadows


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "shadow.db")

    def tearDown(self):
        self.conn.close()
        try:
            self.tmp.cleanup()
        except PermissionError:
            pass

    def test_skip_still_records_the_favored_pick(self):
        record_shadow(
            self.conn,
            "W1",
            {
                "ts": 1,
                "p_up": 0.93,
                "yes_ask": 0.97,
                "no_ask": 0.04,
                "spot": 100_400,
                "strike": 100_000,
                "mins_left": 6,
            },
        )
        row = self.conn.execute("SELECT * FROM shadow_windows WHERE ticker = 'W1'").fetchone()
        self.assertEqual(row["best_side"], "UP")
        self.assertEqual(row["skip_reason"], "ask is above the buy cap")
        settle_shadows(self.conn, "W1", "yes")
        scored = self.conn.execute("SELECT best_pnl, why FROM shadow_windows WHERE ticker = 'W1'").fetchone()
        self.assertIsNotNone(scored["best_pnl"])
        self.assertIn("would pick UP", scored["why"])
        self.assertIn("desk skipped", scored["why"])

    def test_untradeable_ask_is_not_scored_as_a_dollar(self):
        skipped = record_shadow(
            self.conn,
            "W2",
            {
                "ts": 1,
                "p_up": 1.0,
                "yes_ask": 1.0,
                "no_ask": 0.001,
                "spot": 100_400,
                "strike": 100_000,
                "mins_left": 3,
            },
        )
        self.assertIsNone(skipped)
        record_shadow(
            self.conn,
            "W2",
            {
                "ts": 2,
                "p_up": 0.999,
                "yes_ask": 0.999,
                "no_ask": 0.002,
                "spot": 100_400,
                "strike": 100_000,
                "mins_left": 3,
            },
        )
        settle_shadows(self.conn, "W2", "yes")
        scored = self.conn.execute("SELECT best_ask, best_pnl, why FROM shadow_windows WHERE ticker = 'W2'").fetchone()
        self.assertAlmostEqual(scored["best_ask"], 0.999)
        self.assertIsNotNone(scored["best_pnl"])
        self.assertIn("0.999", scored["why"])

    def test_early_rule_asks_for_ninety_five_percent(self):
        self.assertEqual(scan_limits("early95", 12)[0], 0.95)
        self.assertEqual(scan_limits("early95", 6)[0], 0.90)

    def test_late_rule_allows_eighty_percent_near_the_end(self):
        self.assertEqual(scan_limits("late80", 12)[0], 0.95)
        self.assertEqual(scan_limits("late80", 6)[0], 0.80)

    def test_review_keeps_the_default_rule_until_enough_windows(self):
        report = review_shadow(self.conn)
        self.assertEqual(report["rule"], "agree88")
        self.assertIn("still scoring", report["reason"])

    def score(self, trades, rate):
        return {"trades": trades, "wins": round(trades * rate), "win_rate": rate, "pnl": 0.0}

    def test_a_rule_that_rarely_trades_cannot_go_live(self):
        scores = {"agree88": self.score(120, 0.91), "wide95": self.score(14, 1.0)}
        self.assertEqual(pick_entry_rule(scores, scores, 175)[0], "agree88")

    def test_a_frequent_rule_with_a_higher_win_rate_goes_live(self):
        scores = {"agree88": self.score(120, 0.90), "agree90": self.score(100, 0.94)}
        chosen, reason = pick_entry_rule(scores, scores, 175)
        self.assertEqual(chosen, "agree90")
        self.assertIn("94%", reason)

    def test_a_small_lead_or_a_later_slump_keeps_the_default(self):
        scores = {"agree88": self.score(120, 0.90), "agree90": self.score(100, 0.91)}
        self.assertEqual(pick_entry_rule(scores, scores, 175)[0], "agree88")
        scores["agree90"] = self.score(100, 0.95)
        later = {"agree88": self.score(60, 0.92), "agree90": self.score(50, 0.88)}
        self.assertEqual(pick_entry_rule(scores, later, 175)[0], "agree88")

    def test_default_needs_the_model_and_kalshi_to_agree(self):
        def side(p_up, ask):
            trade = buy_limits("agree88", 10, p_up, ask, 0.10, 100_400, 100_000)
            return safe_signal(
                p_up, ask, 0.10, 100_400, 100_000, 10,
                margin=trade["margin"],
                min_chance=trade["chance"],
                max_mins=trade["max_mins"],
                max_ask=trade["max_ask"],
                require_edge=trade["require_edge"],
                min_ask=trade["min_ask"],
            )[0]

        self.assertEqual(side(0.86, 0.90), "UP")
        self.assertEqual(side(0.75, 0.90), "SKIP")
        self.assertEqual(side(0.86, 0.80), "SKIP")
        self.assertEqual(side(0.99, 0.96), "SKIP")

    def test_experiment_rule_can_be_scanned(self):
        self.assertEqual(scan_limits("late92", 6)[0], 0.92)
        self.assertEqual(scan_limits("early97", 12)[0], 0.97)

    def test_sure_buy_needs_the_fee_but_not_the_full_edge(self):
        def side(p_up, ask, rule="sure95_trend80"):
            trade = buy_limits(rule, 6, p_up, ask, 0.10, 100_400, 100_000, "FLAT", "FLAT")
            return safe_signal(
                p_up, ask, 0.10, 100_400, 100_000, 6,
                margin=trade["margin"],
                min_chance=trade["chance"],
                max_mins=trade["max_mins"],
                max_ask=trade["max_ask"],
                require_edge=trade["require_edge"],
                min_ask=trade["min_ask"],
            )[0]

        self.assertEqual(side(0.96, 0.88), "UP")
        self.assertEqual(side(0.92, 0.88), "SKIP")

    def test_no_rule_buys_a_price_that_only_wins_pennies(self):
        for rule in ENTRY_RULES:
            trade = buy_limits(rule, 6, 0.999, 0.97, 0.10, 100_400, 100_000, "UP", "UP")
            side, _edge = safe_signal(
                0.999, 0.97, 0.10, 100_400, 100_000, 6,
                margin=trade["margin"],
                min_chance=trade["chance"],
                max_mins=trade["max_mins"],
                max_ask=trade["max_ask"],
                require_edge=trade["require_edge"],
                min_ask=trade["min_ask"],
            )
            self.assertEqual(side, "SKIP", rule)

    def test_chart_trend_rule_can_buy_at_eighty_percent(self):
        blocked = buy_limits(
            "chart_trend80", 12, 0.83, 0.80, 0.22, 100_400, 100_000, "FLAT", "UP"
        )
        self.assertEqual(blocked["chance"], 0.90)
        allowed = buy_limits(
            "chart_trend80", 12, 0.83, 0.80, 0.22, 100_400, 100_000, "UP", "UP"
        )
        self.assertEqual(allowed["chance"], 0.80)
        side, _edge = safe_signal(
            0.83,
            0.80,
            0.22,
            100_400,
            100_000,
            12,
            min_chance=allowed["chance"],
            max_mins=allowed["max_mins"],
            max_ask=allowed["max_ask"],
            require_edge=allowed["require_edge"],
        )
        self.assertEqual(side, "UP")


if __name__ == "__main__":
    unittest.main()
