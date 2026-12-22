"""Shared CNY conversion policy for quotes, cash, trades and snapshots."""
from math import isfinite

BOUNDS = {"USD": (5.0, 10.0), "HKD": (0.6, 1.3), "JPY": (0.03, 0.09)}
MAX_CACHE_HOURS = 72


class MissingFX(ValueError):
    pass


def valid_rate(currency, rate):
    if not isinstance(rate, (int, float)) or not isfinite(rate) or rate <= 0:
        return False
    if currency == "CNY":
        return rate == 1
    if currency in BOUNDS:
        low, high = BOUNDS[currency]
        return low <= rate <= high
    return bool(currency) and rate != 1


def required_rate(fx, currency):
    if currency == "CNY":
        return 1.0
    rate = fx.get(currency)
    if not valid_rate(currency, rate):
        raise MissingFX(f"{currency} 汇率缺失、过期或异常，已暂停折算")
    return rate


def cached_rates(conn):
    rows = conn.execute("""
        SELECT currency, rate_to_cny FROM fx_rates
        WHERE (julianday('now') - julianday(updated_at,'utc')) * 24 BETWEEN 0 AND ?
    """, (MAX_CACHE_HOURS,))
    return {c: r for c, r in rows if valid_rate(c, r)}


def acceptable(currency, live, cache):
    return valid_rate(currency, live) and (currency not in cache or abs(live / cache[currency] - 1) <= .15)
