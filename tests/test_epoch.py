import tempfile
import time
import unittest
from pathlib import Path

from kalshi_btc.db import connect, load_epoch, save_epoch
from kalshi_btc.gates import safety_gates


class EpochTests(unittest.TestCase):
    def test_daily_loss_ignores_paper_losses_from_before_the_epoch(self):
        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "epoch.db")
        now = time.time()
        conn.execute(
            """
            INSERT INTO paper_trades(ticker, ts, side, price, fee, pnl, exit_ts)
            VALUES ('OLD', ?, 'UP', 0.50, 0.02, -5.20, ?)
            """,
            (now - 20, now - 10),
        )
        conn.commit()
        save_epoch(conn, now)
        self.assertEqual(load_epoch(conn), now)
        gates = safety_gates(
            conn,
            {
                "yes_bid": 0.49,
                "yes_ask": 0.50,
                "no_bid": 0.50,
                "no_ask": 0.51,
                "yes_ask_size": 5,
                "no_ask_size": 5,
            },
            100_000,
            100_000,
            0.62,
            8,
        )
        conn.close()
        try:
            tmp.cleanup()
        except PermissionError:
            pass
        self.assertTrue(gates["daily_loss"])


if __name__ == "__main__":
    unittest.main()
