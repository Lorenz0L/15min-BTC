"""Scan the open BTC 15-minute market, log a snapshot, and maybe paper trade.

This module never sends an order to Kalshi.
"""

import json
from datetime import datetime, timezone

import requests

from kalshi_btc import config
from kalshi_btc.chart import chart_bias, chart_pattern
from kalshi_btc.config import (
    MAX_MINUTES_LEFT,
    MAX_PROB,
    MIN_MINUTES_LEFT,
    MIN_PROB,
)
from kalshi_btc.fees import taker_fee
from kalshi_btc.gates import favored_side, log_decision, safety_gates, skip_reason
from kalshi_btc.shadow import buy_limits, load_entry_rule, record_shadow, settle_shadows
from kalshi_btc.learn import collect_votes, load_rule, load_time_rule, time_margin, vote_allows
from kalshi_btc.market_data import (
    coinbase_candles,
    coinbase_sigma_per_minute,
    coinbase_spot,
    market_by_ticker,
    open_btc_market,
    orderbook_quotes,
    quotes_from_market,
)
from kalshi_btc.patterns import read_candles
from kalshi_btc.predictor import choose_signal, predict_up
from kalshi_btc import broker
from kalshi_btc.exits import decide_exit
from kalshi_btc.scalp import (
    maybe_exit_scalps,
    maybe_reverse_scalps,
    open_scalp_buys,
    open_scalp_trades,
    settle_scalps,
)
from kalshi_btc.stake import paper_size, trade_count
from kalshi_btc.explore import maybe_explore_buys, settle_explore
from kalshi_btc.stoplog import record_hold_quote, score_stop_notes
from kalshi_btc.settings import apply_exit_settings
from kalshi_btc.trade_log import exit_detail
from kalshi_btc.train import apply_trained


def write_paper_log(conn, ticker, event, detail):
    conn.execute(
        "INSERT INTO paper_log(ts, ticker, event, detail) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).timestamp(), ticker, event, detail),
    )


def _mins_left(close_time):
    close = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
    return (close - datetime.now(timezone.utc)).total_seconds() / 60


_CLOSE_TIMES = {}


def _quotes(ticker, market=None):
    """Prefer the live order book; fall back to the market summary."""
    try:
        return orderbook_quotes(ticker)
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        print(f"{ticker}  order book unavailable ({exc}), using summary price")
        return quotes_from_market(market if market is not None else market_by_ticker(ticker))


def scan_once(conn):
    apply_exit_settings(conn)
    market = open_btc_market()
    if market is None:
        print("No open KXBTC15M market")
        return None

    ticker = market["ticker"]
    _CLOSE_TIMES[ticker] = market["close_time"]
    mins = _mins_left(market["close_time"])
    if mins <= 0:
        print(f"{ticker}  window already closed")
        return None
    strike = market.get("floor_strike")

    conn.execute(
        "INSERT OR IGNORE INTO results(ticker, result, rules) VALUES (?, NULL, ?)",
        (ticker, market.get("rules_primary") or ""),
    )

    if strike in (None, ""):
        conn.commit()
        print(f"{ticker}  target not posted yet")
        return None

    strike = float(strike)
    spot = coinbase_spot()
    sigma = coinbase_sigma_per_minute()
    candles = coinbase_candles()
    closes = [candle["close"] for candle in candles]
    chart_side = chart_bias(closes, sigma)
    pattern = chart_pattern(closes)
    reading = read_candles(candles)
    p_up = apply_trained(
        conn, predict_up(spot, strike, mins, sigma), mins, chart_side, pattern, reading
    )
    # Read prices last so a paper fill uses the freshest quote.
    quotes = _quotes(ticker, market)
    yes_bid, yes_ask = quotes["yes_bid"], quotes["yes_ask"]
    no_bid, no_ask = quotes["no_bid"], quotes["no_ask"]

    tradable = MIN_MINUTES_LEFT <= mins <= MAX_MINUTES_LEFT
    entry = load_entry_rule(conn)
    trade = buy_limits(
        entry.get("rule", "safe90"),
        mins,
        p_up,
        yes_ask,
        no_ask,
        spot,
        strike,
        chart_side,
        reading["trend"],
    )
    min_chance, max_mins = trade["chance"], trade["max_mins"]
    margin = trade["margin"]
    if margin is None:
        margin = time_margin(mins, load_time_rule(conn).get("rule", "flat"))
    if tradable:
        signal, edge = choose_signal(
            p_up,
            MIN_PROB,
            MAX_PROB,
            chart_side=chart_side,
            spot=spot,
            strike=strike,
            pattern=pattern,
            yes_ask=yes_ask,
            no_ask=no_ask,
            margin=margin,
            mins_left=mins,
            min_chance=min_chance,
            max_mins=max_mins,
            max_ask=trade["max_ask"],
            require_edge=trade["require_edge"],
            min_ask=trade["min_ask"],
        )
    else:
        signal, edge = "SKIP", None
    gates = safety_gates(conn, quotes, spot, strike, p_up, mins)
    votes = collect_votes(
        p_up, chart_side, pattern, reading["candle_pattern"], reading["trend"]
    )
    rule = load_rule(conn).get("rule", "price")
    gates["votes"] = vote_allows(signal, votes, rule) if signal in ("UP", "DOWN") else True
    if signal in ("UP", "DOWN") and not gates["ok"]:
        signal = "SKIP"
    if signal in ("UP", "DOWN") and not gates["votes"]:
        signal = "SKIP"

    conn.execute(
        """
        INSERT INTO snapshots(
            ts, ticker, spot, strike, mins_left, sigma,
            yes_bid, yes_ask, no_bid, no_ask, p_up, signal, edge, chart_side, pattern,
            body, upper_wick, lower_wick, trend, candle_pattern
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            datetime.now(timezone.utc).timestamp(),
            ticker,
            spot,
            strike,
            mins,
            sigma,
            yes_bid,
            yes_ask,
            no_bid,
            no_ask,
            p_up,
            signal,
            edge,
            chart_side,
            pattern,
            reading["body"],
            reading["upper_wick"],
            reading["lower_wick"],
            reading["trend"],
            reading["candle_pattern"],
        ),
    )

    holding = open_paper_trade(conn, ticker)
    paper = None
    already = conn.execute(
        "SELECT ticker FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone()
    gates["one_trade"] = already is None
    if already is not None:
        gates["ok"] = False
    if holding is None and signal in ("UP", "DOWN") and gates["ok"]:
        ask = yes_ask if signal == "UP" else no_ask
        size = quotes.get("yes_ask_size") if signal == "UP" else quotes.get("no_ask_size")
        planned = paper_size(conn, ask)
        if planned is None or (size is not None and size + 1e-12 < planned["count"]):
            gates["size"] = False
            gates["ok"] = False
            signal = "SKIP"
        else:
            paper = maybe_paper_trade(conn, ticker, signal, p_up, yes_ask, no_ask, votes)
            if paper is not None:
                record_hold_quote(
                    conn,
                    ticker,
                    paper["side"],
                    yes_bid,
                    no_bid,
                    mins,
                )
    explore = []
    if paper is None:
        explore = maybe_explore_buys(
            conn,
            ticker,
            {
                "p_up": p_up,
                "spot": spot,
                "strike": strike,
                "mins_left": mins,
                "chart_side": chart_side,
                "trend": reading["trend"],
            },
            quotes,
            gates,
        )
    log_decision(conn, ticker, p_up, quotes, signal, edge, gates, paper is not None, votes)
    record_shadow(
        conn,
        ticker,
        {
            "ts": datetime.now(timezone.utc).timestamp(),
            "p_up": p_up,
            "yes_ask": yes_ask,
            "no_ask": no_ask,
            "spot": spot,
            "strike": strike,
            "mins_left": mins,
            "chart_side": chart_side,
            "trend": reading["trend"],
        },
        live_side=signal if paper is not None else None,
        min_chance=min_chance,
        max_mins=max_mins,
        rule=entry.get("rule", "safe90"),
    )
    if paper is not None:
        broker.on_signal(conn, ticker, signal, yes_ask if signal == "UP" else no_ask)

    exit_trade = maybe_exit_trade(conn, ticker, yes_bid, no_bid)
    scalp_exits = maybe_exit_scalps(conn, ticker, yes_bid, no_bid)
    maybe_reverse_scalps(
        conn,
        ticker,
        yes_bid,
        no_bid,
        yes_ask,
        no_ask,
        {
            "p_up": p_up,
            "chart_side": chart_side,
            "pattern": pattern,
            "spot": spot,
            "strike": strike,
            "mins": mins,
        },
    )
    conn.commit()
    already = conn.execute(
        "SELECT side, pnl FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone()

    if paper:
        p_text = "n/a" if p_up is None else f"{p_up:.0%}"
        yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
        buy = {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(signal, "DO NOT BUY")
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"BTC {spot:,.2f} vs {strike:,.2f}  "
            f"model Up {p_text}  Up ask {yes_text}  chart {chart_side}"
        )
        print(f"  {buy}")
        print(
            f"  paper {paper['side']} {paper['count']} @ {paper['price']:.2f}  "
            f"fee {paper['fee']:.2f}  paid ${paper['paid']:.2f}"
        )
        print(f"  {paper['detail']}")
    elif explore:
        p_text = "n/a" if p_up is None else f"{p_up:.0%}"
        yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"BTC {spot:,.2f} vs {strike:,.2f}  "
            f"model Up {p_text}  Up ask {yes_text}  chart {chart_side}"
        )
        print("  DO NOT BUY")
        for item in explore:
            print(
                f"  explore {item['rule']} {item['side']} {item['count']} @ {item['price']:.2f}  "
                f"fee {item['fee']:.2f}"
            )
    elif holding is not None:
        bid = yes_bid if holding["side"] == "UP" else no_bid
        bid_text = "n/a" if bid is None else f"{bid:.2f}"
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"holding {holding['side']} @ {holding['price']:.2f}  bid {bid_text}"
        )
        print("  waiting for stop, take profit, or window close")
    elif already is not None:
        print(f"{ticker}  {mins:4.1f}m left  already traded this window")
        print("  waiting for the window to close")
    else:
        p_text = "n/a" if p_up is None else f"{p_up:.0%}"
        yes_text = "n/a" if yes_ask is None else f"{yes_ask:.2f}"
        buy = {"UP": "BUY UP", "DOWN": "BUY DOWN"}.get(signal, "DO NOT BUY")
        print(
            f"{ticker}  {mins:4.1f}m left  "
            f"BTC {spot:,.2f} vs {strike:,.2f}  "
            f"model Up {p_text}  Up ask {yes_text}  chart {chart_side}"
        )
        print(f"  {buy}")
        pick = favored_side(p_up, yes_ask, no_ask, spot, strike)
        if pick is not None:
            ask_text = "n/a" if pick["ask"] is None else (
                f"{pick['ask']:.3f}" if abs(pick["ask"] * 100 - round(pick["ask"] * 100)) > 1e-9 else f"{pick['ask']:.2f}"
            )
            reason = skip_reason(
                p_up,
                yes_ask,
                no_ask,
                spot,
                strike,
                mins,
                min_chance,
                max_mins,
                margin=margin,
                max_ask=trade["max_ask"],
                require_edge=trade["require_edge"],
                min_ask=trade["min_ask"],
            )
            if reason == "ready" and not gates.get("size", True):
                reason = "not enough size for the buy-in"
            print(
                f"  would pick {pick['side']} at {ask_text}  "
                f"chance {pick['chance']:.0%}  {reason}"
            )
    if exit_trade:
        print(
            f"  paper SELL {exit_trade['side']} @ {exit_trade['exit_price']:.2f}  "
            f"{exit_trade['reason']}  pnl ${exit_trade['pnl']:.2f}"
        )
        print(f"  {exit_trade['detail']}")
    _print_scalp_exits(scalp_exits)
    return {"ticker": ticker, "signal": signal, "p_up": p_up}


def open_any_paper_trade(conn):
    """Return the open paper trade, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts, peak_bid, fee, contracts, budget FROM paper_trades
        WHERE pnl IS NULL
        ORDER BY ts DESC
        LIMIT 1
        """
    ).fetchone()


def check_hold(conn):
    """Refresh the held contract price and sell if stop or take profit hits."""
    apply_exit_settings(conn)
    trade = open_any_paper_trade(conn)
    paper_open = trade is not None
    if trade is None:
        live = broker.open_live_trade(conn, broker.load_broker(conn)["env"])
        scalps = open_scalp_trades(conn)
        if live is None and not scalps:
            return None
        trade = live if live is not None else scalps[0]

    ticker = trade["ticker"]
    market = None
    if ticker not in _CLOSE_TIMES:
        market = market_by_ticker(ticker)
        if market.get("close_time"):
            _CLOSE_TIMES[ticker] = market["close_time"]
    close_time = _CLOSE_TIMES.get(ticker)
    mins = _mins_left(close_time) if close_time else None
    quotes = _quotes(ticker, market)
    yes_bid, yes_ask = quotes["yes_bid"], quotes["yes_ask"]
    no_bid, no_ask = quotes["no_bid"], quotes["no_ask"]
    conn.execute(
        """
        INSERT OR REPLACE INTO live_quotes(
            ticker, ts, mins_left, yes_bid, yes_ask, no_bid, no_ask
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ticker,
            datetime.now(timezone.utc).timestamp(),
            mins,
            yes_bid,
            yes_ask,
            no_bid,
            no_ask,
        ),
    )
    exit_trade = None
    scalp_exits = []
    if paper_open and (mins is None or mins > 0):
        record_hold_quote(conn, ticker, trade["side"], yes_bid, no_bid, mins)
    if mins is None or mins > 0:
        if paper_open:
            exit_trade = maybe_exit_trade(conn, ticker, yes_bid, no_bid)
        scalp_exits = maybe_exit_scalps(conn, ticker, yes_bid, no_bid)
        maybe_reverse_scalps(
            conn,
            ticker,
            yes_bid,
            no_bid,
            yes_ask,
            no_ask,
            _reverse_context(conn, ticker, market, mins),
        )
        # A scalp test can still be open on an earlier window after the paper desk sold.
        for scalp in open_scalp_trades(conn):
            if scalp["ticker"] != ticker:
                _refresh_and_exit_scalp(conn, scalp["ticker"])
    conn.commit()
    broker.watch(conn, ticker, yes_bid, no_bid, mins)
    bid = yes_bid if trade["side"] == "UP" else no_bid
    bid_text = "n/a" if bid is None else f"{bid:.2f}"
    print(
        f"{trade['ticker']}  holding {trade['side']} @ {trade['price']:.2f}  "
        f"bid {bid_text}"
    )
    if exit_trade:
        print(
            f"  paper SELL {exit_trade['side']} @ {exit_trade['exit_price']:.2f}  "
            f"{exit_trade['reason']}  pnl ${exit_trade['pnl']:.2f}"
        )
        print(f"  {exit_trade['detail']}")
    _print_scalp_exits(scalp_exits)
    return exit_trade


def _print_scalp_exits(scalp_exits):
    extra_closed = 0
    for closed in scalp_exits:
        if closed.get("style") == "extra":
            extra_closed += 1
            continue
        kind = "floor" if closed.get("style") == "floor" else f"for ${closed['target']:.0f}"
        print(
            f"  scalp ${closed['budget']:.0f} {kind} "
            f"SELL {closed['side']} @ {closed['exit_price']:.2f}  "
            f"{closed['reason']}  pnl ${closed['pnl']:.2f}"
        )
    if extra_closed:
        print(f"  extra scalps closed: {extra_closed}")


def _refresh_and_exit_scalp(conn, ticker):
    market = None
    if ticker not in _CLOSE_TIMES:
        market = market_by_ticker(ticker)
        if market.get("close_time"):
            _CLOSE_TIMES[ticker] = market["close_time"]
    close_time = _CLOSE_TIMES.get(ticker)
    mins = _mins_left(close_time) if close_time else None
    if mins is not None and mins <= 0:
        return
    quotes = _quotes(ticker, market)
    maybe_exit_scalps(conn, ticker, quotes["yes_bid"], quotes["no_bid"])
    maybe_reverse_scalps(
        conn,
        ticker,
        quotes["yes_bid"],
        quotes["no_bid"],
        quotes["yes_ask"],
        quotes["no_ask"],
        _reverse_context(conn, ticker, market, mins),
    )


def _reverse_context(conn, ticker, market, mins):
    """Live model, chart, and price context for the reverse scalp test."""
    try:
        if market is None:
            market = market_by_ticker(ticker)
        strike = market.get("floor_strike")
        if strike in (None, "") or mins is None:
            return None
        spot = coinbase_spot()
        sigma = coinbase_sigma_per_minute()
        candles = coinbase_candles()
        closes = [candle["close"] for candle in candles]
        chart_side = chart_bias(closes, sigma)
        pattern = chart_pattern(closes)
        reading = read_candles(candles)
        p_up = apply_trained(
            conn, predict_up(spot, float(strike), mins, sigma), mins, chart_side, pattern, reading
        )
        return {
            "p_up": p_up,
            "chart_side": chart_side,
            "pattern": pattern,
            "spot": spot,
            "strike": float(strike),
            "mins": mins,
        }
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None


def open_paper_trade(conn, ticker):
    """Return the open paper trade for this window, if one is still held."""
    return conn.execute(
        """
        SELECT ticker, side, price, ts, peak_bid, fee, contracts, budget FROM paper_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchone()


def maybe_paper_trade(conn, ticker, signal, p_up, yes_ask, no_ask, votes=None):
    """Record at most one simulated buy per window, at the first signal."""
    existing = conn.execute(
        "SELECT ticker FROM paper_trades WHERE ticker = ?", (ticker,)
    ).fetchone()
    if existing:
        return None

    price = yes_ask if signal == "UP" else no_ask
    planned = paper_size(conn, price)
    if planned is None:
        return None
    count = planned["count"]
    fee = planned["fee"]
    p_side = p_up if signal == "UP" else (None if p_up is None else 1.0 - p_up)
    conn.execute(
        """
        INSERT INTO paper_trades(ticker, ts, side, price, fee, p_side, votes, contracts, budget)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ticker,
            datetime.now(timezone.utc).timestamp(),
            signal,
            price,
            fee,
            p_side,
            None if votes is None else json.dumps(votes),
            count,
            planned["budget"],
        ),
    )
    detail = (
        f"{signal} {count} @ {price:.2f}  fee {fee:.2f}  "
        f"paid {planned['paid']:.2f}  buy-in ${planned['budget']:.0f}"
    )
    write_paper_log(conn, ticker, "BUY", detail)
    open_scalp_buys(conn, ticker, signal, price)
    return {
        "side": signal,
        "price": price,
        "fee": fee,
        "count": count,
        "paid": planned["paid"],
        "budget": planned["budget"],
        "detail": detail,
    }


def maybe_exit_trade(conn, ticker, yes_bid, no_bid):
    """Sell an open paper contract if the bid hits the stop, take profit, or rising floor."""
    trade = conn.execute(
        """
        SELECT side, price, fee, peak_bid, contracts FROM paper_trades
        WHERE ticker = ? AND pnl IS NULL
        """,
        (ticker,),
    ).fetchone()
    if trade is None:
        return None

    bid = yes_bid if trade["side"] == "UP" else no_bid
    if bid is None or not 0 < bid < 1:
        return None

    stop_pct = config.STOP_LOSS_PCT
    take_pct = config.TAKE_PROFIT_PCT
    reason, peak, floor = decide_exit(
        trade["price"],
        bid,
        trade["peak_bid"],
        stop_pct,
        take_pct,
    )
    if peak != trade["peak_bid"]:
        conn.execute(
            "UPDATE paper_trades SET peak_bid = ? WHERE ticker = ?",
            (peak, ticker),
        )
    if reason is None:
        return None

    count = trade_count(trade)
    exit_fee = taker_fee(bid, count)
    if exit_fee is None:
        return None
    pnl = count * bid - count * trade["price"] - trade["fee"] - exit_fee
    stop_price = floor if reason == "RISING FLOOR" else (
        None if stop_pct is None else trade["price"] * (1 - stop_pct / 100)
    )
    take_price = None if take_pct is None else trade["price"] * (1 + take_pct / 100)
    detail = exit_detail(
        trade["price"],
        trade["fee"],
        pnl,
        bid,
        exit_fee,
        reason=reason,
        stop_price=stop_price,
        take_price=take_price,
        count=count,
    )
    conn.execute(
        """
        UPDATE paper_trades
        SET exit_price = ?, exit_fee = ?, exit_reason = ?, exit_ts = ?, pnl = ?
        WHERE ticker = ?
        """,
        (bid, exit_fee, reason, datetime.now(timezone.utc).timestamp(), pnl, ticker),
    )
    write_paper_log(conn, ticker, reason, detail)
    return {
        "side": trade["side"],
        "exit_price": bid,
        "reason": reason,
        "pnl": pnl,
        "detail": detail,
    }


def _score_settled_window(conn, ticker, result):
    """Score paper, scalp, and shadow rows for a window that already has a result."""
    settle_paper(conn, ticker, result)
    settle_scalps(conn, ticker, result)
    settle_shadows(conn, ticker, result)
    settle_explore(conn, ticker, result)


def settle(conn):
    """Fill in official results and score any paper trades for those windows."""
    pending = conn.execute("SELECT ticker FROM results WHERE result IS NULL").fetchall()
    updated = 0
    for row in pending:
        ticker = row["ticker"]
        market = market_by_ticker(ticker)
        result = (market.get("result") or "").lower()
        if result not in ("yes", "no"):
            continue
        expiration = market.get("expiration_value")
        expiration_value = float(expiration) if expiration not in (None, "") else None
        conn.execute(
            """
            UPDATE results
            SET result = ?, expiration_value = ?, settled_ts = ?
            WHERE ticker = ?
            """,
            (result, expiration_value, datetime.now(timezone.utc).timestamp(), ticker),
        )
        _score_settled_window(conn, ticker, result)
        updated += 1
    # Backfill can store the official result first. An open paper trade then
    # stays unscored, and the desk keeps reading that closed book.
    leftover = conn.execute(
        """
        SELECT DISTINCT r.ticker, r.result, r.settled_ts
        FROM results r
        WHERE lower(r.result) IN ('yes', 'no')
          AND (
            EXISTS (
                SELECT 1 FROM paper_trades p
                WHERE p.ticker = r.ticker AND p.pnl IS NULL
            )
            OR EXISTS (
                SELECT 1 FROM scalp_trades s
                WHERE s.ticker = r.ticker AND s.pnl IS NULL
            )
            OR EXISTS (
                SELECT 1 FROM explore_trades e
                WHERE e.ticker = r.ticker AND e.pnl IS NULL
            )
          )
        """
    ).fetchall()
    for row in leftover:
        result = (row["result"] or "").lower()
        _score_settled_window(conn, row["ticker"], result)
        if row["settled_ts"] is None:
            conn.execute(
                "UPDATE results SET settled_ts = ? WHERE ticker = ?",
                (datetime.now(timezone.utc).timestamp(), row["ticker"]),
            )
        updated += 1
    broker.settle(conn)
    if updated:
        conn.commit()
    return updated


def settle_paper(conn, ticker, result):
    trade = conn.execute(
        "SELECT side, price, fee, contracts FROM paper_trades WHERE ticker = ? AND pnl IS NULL",
        (ticker,),
    ).fetchone()
    if trade is None:
        return None
    won = (trade["side"] == "UP" and result == "yes") or (
        trade["side"] == "DOWN" and result == "no"
    )
    count = trade_count(trade)
    payout = 1.0 if won else 0.0
    pnl = count * payout - count * trade["price"] - trade["fee"]
    detail = exit_detail(
        trade["price"],
        trade["fee"],
        pnl,
        payout,
        0,
        reason="SETTLEMENT",
        count=count,
    )
    conn.execute(
        """
        UPDATE paper_trades
        SET result = ?, pnl = ?, exit_reason = 'SETTLEMENT'
        WHERE ticker = ?
        """,
        (result, pnl, ticker),
    )
    write_paper_log(conn, ticker, "SETTLEMENT", detail)
    print(f"  paper SETTLED {trade['side']}  {detail}")
    score_stop_notes(conn, ticker)
    return pnl
