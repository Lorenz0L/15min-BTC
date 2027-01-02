"""Compare the starter model with Kalshi's own prices after windows settle."""

from kalshi_btc.db import connect


def brier(pairs):
    if not pairs:
        return None
    return sum((probability - outcome) ** 2 for probability, outcome in pairs) / len(pairs)


def accuracy(pairs):
    if not pairs:
        return None
    correct = 0
    for probability, outcome in pairs:
        guess_up = probability >= 0.5
        if guess_up == bool(outcome):
            correct += 1
    return correct / len(pairs)


def window_rows(conn, since=None):
    """One snapshot per settled window: the one closest to 8 minutes left.

    Snapshots from the same window are not independent, so window-level
    scores are the ones to trust. `since` keeps only snapshots from that
    time onward, so a new score section can start clean.
    """
    since = 0 if since is None else float(since)
    return conn.execute(
        """
        SELECT s.ticker, s.p_up, s.yes_bid, s.yes_ask, s.mins_left, r.result
        FROM snapshots s
        JOIN results r ON r.ticker = s.ticker
        WHERE r.result IN ('yes', 'no')
          AND s.ts >= ?
          AND s.p_up IS NOT NULL
          AND s.yes_bid IS NOT NULL
          AND s.yes_ask IS NOT NULL
          AND s.id = (
              SELECT s2.id FROM snapshots s2
              WHERE s2.ticker = s.ticker
                AND s2.ts >= ?
                AND s2.p_up IS NOT NULL
                AND s2.yes_bid IS NOT NULL
                AND s2.yes_ask IS NOT NULL
              ORDER BY ABS(s2.mins_left - 8.0), s2.id
              LIMIT 1
          )
        """,
        (since, since),
    ).fetchall()


def score(conn=None):
    own = conn is None
    conn = conn or connect()
    rows = window_rows(conn)
    if not rows:
        print("No settled windows with usable snapshots yet.")
        if own:
            conn.close()
        return

    model = []
    market = []
    for row in rows:
        outcome = 1.0 if row["result"] == "yes" else 0.0
        midpoint = (row["yes_bid"] + row["yes_ask"]) / 2
        model.append((row["p_up"], outcome))
        market.append((midpoint, outcome))

    print(f"{len(rows)} settled windows, using the snapshot closest to 8 minutes left")
    print("Brier score (lower is better)")
    print(f"  model  {brier(model):.4f}")
    print(f"  market {brier(market):.4f}")
    print("Direction accuracy (guess Up when probability >= 50%)")
    print(f"  model  {accuracy(model):.1%}")
    print(f"  market {accuracy(market):.1%}")

    trades = conn.execute(
        """
        SELECT side, price, fee, pnl, result, exit_reason
        FROM paper_trades
        WHERE pnl IS NOT NULL
        """
    ).fetchall()
    print(f"Paper trades closed: {len(trades)}")
    if trades:
        wins = sum(1 for trade in trades if trade["pnl"] > 0)
        pnl = sum(trade["pnl"] for trade in trades)
        print(f"  profitable exits {wins / len(trades):.1%}")
        print(f"  net P&L  ${pnl:.2f}  (1 contract, estimated fees)")
        print("  Early exits sell at the bid. Settlement still pays $1 or $0.")

    if own:
        conn.close()
