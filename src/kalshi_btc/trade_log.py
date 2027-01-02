"""One-line trade logs: contract-price move versus money after fees."""


def _blank(value):
    if value is None:
        return True
    try:
        return value != value
    except Exception:
        return False


def _pct(part, whole):
    if not whole:
        return "n/a"
    return f"{part / whole * 100:+.0f}%"


def exit_price_of(side, result, exit_price):
    if not _blank(exit_price):
        return float(exit_price)
    won = (side == "UP" and result == "yes") or (side == "DOWN" and result == "no")
    return 1.0 if won else 0.0


def exit_detail(
    price,
    fee,
    pnl,
    exit_price,
    exit_fee=0.0,
    reason="",
    stop_price=None,
    take_price=None,
    count=1,
):
    """Explain a closed trade the same way the Trades tab counts it."""
    price = float(price)
    fee = float(fee or 0)
    exit_fee = float(exit_fee or 0)
    pnl = float(pnl)
    exit_price = float(exit_price)
    count = int(count or 1)
    cost = price * count + fee
    bits = [f"bought {price:.2f}", f"sold {exit_price:.2f}"]
    if reason == "STOP LOSS" and stop_price is not None:
        bits.append(f"stop {float(stop_price):.2f}")
        if exit_price + 1e-9 < float(stop_price):
            bits.append("sold under the stop")
    if reason == "RISING FLOOR" and stop_price is not None:
        bits.append(f"floor {float(stop_price):.2f}")
        if exit_price + 1e-9 < float(stop_price):
            bits.append("sold under the floor")
    if reason == "TAKE PROFIT" and take_price is not None:
        bits.append(f"take {float(take_price):.2f}")
    bits.append(f"price {_pct(exit_price - price, price)}")
    bits.append(f"money {_pct(pnl, cost)}")
    bits.append(f"fees {fee + exit_fee:.2f}")
    bits.append(f"paid {cost:.2f}")
    bits.append(f"pnl {pnl:+.2f}")
    return "  ".join(bits)


def paper_exit_detail(row, stop_pct=None, take_pct=None):
    """Build a log line from a paper_trades row."""
    reason = row["exit_reason"] if not _blank(row.get("exit_reason")) else "SETTLEMENT"
    result = None if _blank(row.get("result")) else row.get("result")
    exit_price = exit_price_of(row["side"], result, row.get("exit_price"))
    exit_fee = 0 if _blank(row.get("exit_fee")) else row.get("exit_fee")
    stop_price = None
    take_price = None
    if reason == "STOP LOSS" and stop_pct is not None:
        stop_price = float(row["price"]) * (1 - float(stop_pct) / 100)
    if reason == "TAKE PROFIT" and take_pct is not None:
        take_price = float(row["price"]) * (1 + float(take_pct) / 100)
    count = row.get("contracts")
    return exit_detail(
        row["price"],
        row["fee"],
        row["pnl"],
        exit_price,
        exit_fee,
        reason=reason,
        stop_price=stop_price,
        take_price=take_price,
        count=1 if count is None or count != count else int(count),
    )
