import tempfile
import unittest
from pathlib import Path

from kalshi_btc import broker, config
from kalshi_btc.autotrade import KalshiError, order_body
from kalshi_btc.db import connect


class FakeAccount:
    def __init__(self, fill=1, price=None, result=None, fail=False):
        self.fill = fill
        self.price = price
        self.result_value = result
        self.fail = fail
        self.orders = []

    def order(self, ticker, action, side, price, count):
        if self.fail:
            raise KalshiError("network down")
        self.orders.append((ticker, action, side, price, count))
        fill_price = self.price if self.price is not None and action == "buy" else price
        return {"filled": self.fill, "price": fill_price, "fee": 0.02, "order_id": "o1"}

    def result(self, ticker):
        return self.result_value


class OrderBodyTests(unittest.TestCase):
    def test_each_action_maps_to_the_yes_book(self):
        cases = [
            (("buy", "UP", 0.62), "bid", "0.6200"),
            (("sell", "UP", 0.70), "ask", "0.7000"),
            (("buy", "DOWN", 0.40), "ask", "0.6000"),
            (("sell", "DOWN", 0.55), "bid", "0.4500"),
        ]
        for (action, side, price), book_side, yes_price in cases:
            body = order_body("T", action, side, price, 1, "abc")
            self.assertEqual((body["side"], body["price"]), (book_side, yes_price))
            self.assertEqual(body["time_in_force"], "immediate_or_cancel")
            self.assertEqual(body["reduce_only"], action == "sell")


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "test.db")
        self.old_stop, self.old_take = config.STOP_LOSS_PCT, config.TAKE_PROFIT_PCT
        config.STOP_LOSS_PCT, config.TAKE_PROFIT_PCT = 50.0, 70.0
        broker.save_broker(self.conn, key_id="k", key_path="unused.key", contracts=2)

    def tearDown(self):
        config.STOP_LOSS_PCT, config.TAKE_PROFIT_PCT = self.old_stop, self.old_take
        self.conn.close()
        self.tmp.cleanup()

    def test_nothing_is_ordered_while_switched_off(self):
        account = FakeAccount()
        self.assertIsNone(broker.on_signal(self.conn, "W1", "UP", 0.60, account))
        self.assertEqual(account.orders, [])

    def test_buy_records_the_fill_and_sells_at_the_stop(self):
        broker.arm(self.conn)
        account = FakeAccount(fill=2, price=0.61)
        broker.on_signal(self.conn, "W2", "UP", 0.60, account)
        self.assertEqual(account.orders, [("W2", "buy", "UP", 0.60, 2)])
        trade = broker.open_live_trade(self.conn, "demo")
        self.assertEqual((trade["count"], trade["price"]), (2, 0.61))

        self.assertIsNone(broker.watch(self.conn, "W2", 0.40, 0.60, 5, account))
        pnl = broker.watch(self.conn, "W2", 0.30, 0.70, 5, account)
        self.assertEqual(account.orders[-1], ("W2", "sell", "UP", 0.30, 2))
        # (0.30 - 0.61) * 2 contracts, minus 0.04 buy fee and 0.04 sell fee.
        self.assertAlmostEqual(pnl, -0.70)
        self.assertIsNone(broker.open_live_trade(self.conn, "demo"))

    def test_one_trade_per_window(self):
        broker.arm(self.conn)
        account = FakeAccount()
        broker.on_signal(self.conn, "W3", "DOWN", 0.45, account)
        self.assertIsNone(broker.watch(self.conn, "W3", 0.60, 0.80, 5, account))
        broker.watch(self.conn, "W3", 0.40, 0.70, 5, account)
        broker.on_signal(self.conn, "W3", "UP", 0.60, account)
        self.assertEqual(len(account.orders), 2)
        self.assertEqual(account.orders[-1][1], "sell")

    def test_expensive_contracts_are_skipped(self):
        broker.arm(self.conn)
        broker.save_broker(self.conn, max_price=0.80)
        account = FakeAccount()
        self.assertIsNone(broker.on_signal(self.conn, "W4", "UP", 0.85, account))
        self.assertEqual(account.orders, [])

    def test_daily_loss_limit_switches_buying_off(self):
        broker.arm(self.conn)
        broker.save_broker(self.conn, daily_loss=0.5)
        self.conn.execute(
            "INSERT INTO live_trades(env, ticker, ts, side, count, price, fee, exit_ts, pnl) "
            "VALUES ('demo', 'OLD', 1, 'UP', 1, 0.6, 0.02, ?, -0.62)",
            (broker._now(),),
        )
        account = FakeAccount()
        self.assertIsNone(broker.on_signal(self.conn, "W5", "UP", 0.60, account))
        self.assertFalse(broker.load_broker(self.conn)["armed"])

    def test_failed_buy_switches_buying_off(self):
        broker.arm(self.conn)
        self.assertIsNone(broker.on_signal(self.conn, "W6", "UP", 0.60, FakeAccount(fail=True)))
        self.assertFalse(broker.load_broker(self.conn)["armed"])

    def test_settlement_pays_one_dollar_on_a_win(self):
        broker.arm(self.conn)
        broker.on_signal(self.conn, "W7", "DOWN", 0.40, FakeAccount(price=0.40))
        self.assertEqual(broker.settle(self.conn, FakeAccount(result="no")), 1)
        row = self.conn.execute("SELECT pnl FROM live_trades WHERE ticker = 'W7'").fetchone()
        self.assertAlmostEqual(row["pnl"], 0.58)


if __name__ == "__main__":
    unittest.main()
