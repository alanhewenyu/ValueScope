"""Execution-based daily attribution. Keep original currency until aggregation."""
from collections import defaultdict
from math import isfinite

from backend.services.portfolio_calendar import book_day

# Existing positions only retain final cost, and diluted sales have no closed_trade.
# Record fills atomically with the position. NULL price denotes an unpriced correction.
SCHEMA = """
CREATE TABLE IF NOT EXISTS portfolio_activity (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL, day TEXT NOT NULL, posted_on TEXT NOT NULL,
    broker TEXT NOT NULL, ticker TEXT NOT NULL, market TEXT NOT NULL,
    currency TEXT NOT NULL, quantity REAL NOT NULL, price REAL, fee REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_activity_user_day ON portfolio_activity(user_id, day);
"""


def record(conn, user, broker, ticker, market, currency, quantity, price, fee=0, day=None):
    posted = book_day().isoformat()
    conn.execute("""INSERT INTO portfolio_activity
        (user_id,day,posted_on,broker,ticker,market,currency,quantity,price,fee)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (user, day or posted, posted, broker, ticker, market, currency, quantity, price, fee))


def executions(conn, user, day):
    groups = defaultdict(list)
    for row in conn.execute("SELECT * FROM portfolio_activity WHERE user_id=? AND day=? AND ticker<>'' ORDER BY id",
                            (user, day)):
        groups[row["ticker"], row["broker"]].append(row)
    return groups


def attribution(qty, price, previous, fills, currency, opening_cost=None):
    """Opening shares × move + signed fills × move since fill − fees.
    For a flat position the mark cancels. Use purchase outlay plus opening
    market value as the security-level daily percentage denominator.
    """
    if any(f["price"] is None or f["currency"] != currency for f in fills):
        return None, None
    if not fills and opening_cost is not None:
        return (price - opening_cost) * qty, opening_cost * qty
    opening = qty - sum(f["quantity"] for f in fills)
    if abs(opening) < 1e-8:
        opening = 0
    if opening < 0 or (opening and (not previous or not isfinite(previous) or previous <= 0)):
        return None, None
    base = opening * (previous or 0) if opening else 0
    pnl = price * qty - base
    for fill in fills:
        outlay = fill["quantity"] * fill["price"] + fill["fee"]
        pnl -= outlay
        if fill["quantity"] > 0:
            base += outlay
    return pnl, base
