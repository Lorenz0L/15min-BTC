"""Auto trader: places the bot's buys and sells on a Kalshi account.

Demo and live accounts use the same code; only the host and key differ. The
paper desk keeps running either way, so paper results stay comparable.
"""

from datetime import datetime, timezone

from kalshi_btc import config
from kalshi_btc.autotrade import KalshiAccount
from kalshi_btc.exits import decide_exit
from kalshi_btc.fees import taker_fee
from kalshi_btc.trade_log import exit_detail

DEFAULTS = {
    "broker_env": "demo",
    "broker_armed": "0",
    "broker_key_id": "",
    "broker_key_path": "",
    "broker_contracts": "1",
    "broker_max_price": "0.80",
    "broker_daily_loss": "5.00",
    "broker_traded_since": "",
}


def _now():
    return datetime.now(timezone.utc).timestamp()


def _today_start():
    return datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, str(value)))


def load_broker(conn):
    rows = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}
    values = {key: rows.get(key, default) for key, default in DEFAULTS.items()}
    return {
        "env": values["broker_env"] if values["broker_env"] in ("demo", "live") else "demo",
        "armed": values["broker_armed"] == "1",
        "key_id": values["broker_key_id"].strip(),
        "key_path": values["broker_key_path"].strip(),
        "contracts": max(1, int(float(values["broker_contracts"] or 1))),
        "max_price": float(values["broker_max_price"] or 1),
        "daily_loss": float(values["broker_daily_loss"] or 0),
        "traded_since": values["broker_traded_since"],
    }


def save_broker(conn, **changes):
    for key, value in changes.items():
        if f"broker_{key}" in DEFAULTS:
            _set(conn, f"broker_{key}", value)
    conn.commit()


def arm(conn):
    save_broker(conn, armed="1", traded_since="")


def disarm(conn):
    save_broker(conn, armed="0")


def account_for(settings):
    if not settings["key_id"] or not settings["key_path"]:
        return None
    return KalshiAccount(settings["env"], settings["key_id"], settings["key_path"])


def open_live_trade(conn, env):
    return conn.execute(
        "SELECT * FROM live_trades WHERE env = ? AND pnl IS NULL ORDER BY ts DESC LIMIT 1",
        (env,),
    ).fetchone()


def today_pnl(conn, env):
    row = conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM live_trades WHERE env = ? AND pnl IS NOT NULL AND exit_ts >= ?",
        (env, _today_start()),
    ).fetchone()
    return float(row[0])


def _log(conn, env, ticker, event, detail=""):
    conn.execute(
        "INSERT INTO live_log(ts, env, ticker, event, detail) VALUES (?, ?, ?, ?, ?)",
        (_now(), env, ticker, event, detail),
    )
    conn.commit()
    print(f"  {env} {event} {ticker} {detail}".rstrip())


def _note_once(conn, env, ticker, event, detail):
    """Log a skipped window once instead of on every scan."""
    last = conn.execute(
        "SELECT ticker, event FROM live_log WHERE env = ? ORDER BY id DESC LIMIT 1", (env,)
    ).fetchone()
    if last is None or (last["ticker"], last["event"]) != (ticker, event):
        _log(conn, env, ticker, event, detail)


def _stop_buying(conn, env, reason):
    save_broker(conn, armed="0", traded_since=reason)
    _log(conn, env, None, "STOPPED", reason)


def _payout(side, result):
    return 1.0 if (side == "UP") == (result == "yes") else 0.0


def on_signal(conn, ticker, signal, ask, account=None):
    """Buy on Kalshi when the bot calls UP or DOWN, if every limit allows it."""
    settings = load_broker(conn)
    env = settings["env"]
    if not settings["armed"] or signal not in ("UP", "DOWN"):
        return None
    if conn.execute(
        "SELECT 1 FROM live_trades WHERE env = ? AND ticker = ?", (env, ticker)
    ).fetchone():
        return None
    if open_live_trade(conn, env) is not None:
        _note_once(conn, env, ticker, "SKIP", "still holding the previous window")
        return None
    lost = today_pnl(conn, env)
    if settings["daily_loss"] > 0 and lost <= -settings["daily_loss"]:
        _stop_buying(conn, env, f"daily loss limit hit ({lost:+.2f})")
        return None
    if ask is None or not 0 < ask < 1:
        _note_once(conn, env, ticker, "SKIP", "no seller at any price")
        return None
    if ask > settings["max_price"]:
        _note_once(conn, env, ticker, "SKIP", f"{signal} costs {ask:.2f}, above {settings['max_price']:.2f}")
        return None

    account = account or account_for(settings)
    if account is None:
        _stop_buying(conn, env, "no API key saved")
        return None
    count = settings["contracts"]
    try:
        fill = account.order(ticker, "buy", signal, ask, count)
    except Exception as exc:
        # The order may have reached Kalshi even though the reply failed.
        _stop_buying(conn, env, f"buy failed, check Kalshi: {exc}")
        return None
    if fill["filled"] <= 0:
        _log(conn, env, ticker, "NO FILL", f"buy {signal} at {ask:.2f} found no seller")
        return None

    price = ask if fill["price"] is None else fill["price"]
    fee = taker_fee(price, fill["filled"]) if fill["fee"] is None else fill["fee"] * fill["filled"]
    conn.execute(
        """
        INSERT INTO live_trades(env, ticker, ts, side, count, price, fee, order_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (env, ticker, _now(), signal, fill["filled"], price, fee, fill["order_id"]),
    )
    conn.commit()
    _log(
        conn,
        env,
        ticker,
        "BUY",
        f"{signal} {fill['filled']} @ {price:.2f}  fee {fee:.2f}  paid {price * fill['filled'] + fee:.2f}",
    )
    return fill


def watch(conn, ticker, yes_bid, no_bid, mins_left=None, account=None):
    """Sell a held contract when the stop or take profit is hit."""
    settings = load_broker(conn)
    env = settings["env"]
    trade = open_live_trade(conn, env)
    if trade is None or trade["ticker"] != ticker:
        return None
    if mins_left is not None and mins_left <= 0:
        return None
    bid = yes_bid if trade["side"] == "UP" else no_bid
    if bid is None or not 0 < bid < 1:
        return None

    stop_pct, take_pct = config.STOP_LOSS_PCT, config.TAKE_PROFIT_PCT
    peak = trade["peak_bid"] if "peak_bid" in trade.keys() else None
    reason, peak, floor = decide_exit(trade["price"], bid, peak, stop_pct, take_pct)
    if peak != (trade["peak_bid"] if "peak_bid" in trade.keys() else None):
        conn.execute(
            "UPDATE live_trades SET peak_bid = ? WHERE env = ? AND ticker = ?",
            (peak, env, ticker),
        )
        conn.commit()
    if reason is None:
        return None

    account = account or account_for(settings)
    if account is None:
        _stop_buying(conn, env, "no API key saved")
        return None
    try:
        fill = account.order(ticker, "sell", trade["side"], bid, trade["count"])
    except Exception as exc:
        _log(conn, env, ticker, "SELL FAILED", f"{reason}: {exc}")
        return None
    if fill["filled"] <= 0:
        _log(conn, env, ticker, "NO FILL", f"{reason} sell at {bid:.2f} found no buyer")
        return None

    price = bid if fill["price"] is None else fill["price"]
    fee = taker_fee(price, fill["filled"]) if fill["fee"] is None else fill["fee"] * fill["filled"]
    if fill["filled"] < trade["count"]:
        # Part sold: keep the trade open for what remains and report it.
        conn.execute(
            "UPDATE live_trades SET count = count - ? WHERE env = ? AND ticker = ?",
            (fill["filled"], env, ticker),
        )
        conn.commit()
        _log(conn, env, ticker, "PARTIAL SELL", f"{fill['filled']} @ {price:.2f}")
        return None
    pnl = (price - trade["price"]) * trade["count"] - trade["fee"] - fee
    conn.execute(
        """
        UPDATE live_trades SET exit_ts = ?, exit_price = ?, exit_fee = ?, exit_reason = ?, pnl = ?
        WHERE env = ? AND ticker = ?
        """,
        (_now(), price, fee, reason, pnl, env, ticker),
    )
    conn.commit()
    stop_price = floor if reason == "RISING FLOOR" else (
        None if stop_pct is None else trade["price"] * (1 - stop_pct / 100)
    )
    take_price = None if take_pct is None else trade["price"] * (1 + take_pct / 100)
    _log(
        conn,
        env,
        ticker,
        "SELL",
        f"{reason}  "
        + exit_detail(
            trade["price"],
            trade["fee"],
            pnl,
            price,
            fee,
            reason=reason,
            stop_price=stop_price,
            take_price=take_price,
            count=trade["count"],
        ),
    )
    return pnl


def settle(conn, account=None):
    """Close held trades whose window has an official result."""
    settings = load_broker(conn)
    env = settings["env"]
    rows = conn.execute(
        "SELECT * FROM live_trades WHERE env = ? AND pnl IS NULL", (env,)
    ).fetchall()
    if not rows:
        return 0
    account = account or account_for(settings)
    if account is None:
        return 0
    closed = 0
    for trade in rows:
        result = account.result(trade["ticker"])
        if result is None:
            continue
        pnl = (_payout(trade["side"], result) - trade["price"]) * trade["count"] - trade["fee"]
        conn.execute(
            """
            UPDATE live_trades SET exit_ts = ?, exit_price = ?, exit_fee = 0,
                exit_reason = 'SETTLEMENT', pnl = ?, result = ?
            WHERE env = ? AND ticker = ?
            """,
            (_now(), _payout(trade["side"], result), pnl, result, env, trade["ticker"]),
        )
        conn.commit()
        _log(
            conn,
            env,
            trade["ticker"],
            "SETTLED",
            f"{result}  "
            + exit_detail(
                trade["price"],
                trade["fee"],
                pnl,
                _payout(trade["side"], result),
                0,
                reason="SETTLEMENT",
                count=trade["count"],
            ),
        )
        closed += 1
    return closed
