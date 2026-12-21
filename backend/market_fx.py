"""Shared quotes in trading-currency units per unit of reported currency."""
import math
import threading

from backend import cache, persistent_cache

_TTL = 1800
# Bound the number of locks independently of the number of requested symbols.
_locks = [threading.Lock() for _ in range(16)]


def _positive(raw):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 and math.isfinite(value) else None


def _public_quote(base, quote):
    from modeling.data import fetch_forex_akshare
    from modeling.yfinance_data import fetch_forex_yfinance

    for provider in (fetch_forex_yfinance, fetch_forex_akshare):
        try:
            value = _positive(provider(base, quote))
        except Exception:
            continue
        if value is not None:
            return value
    return None


def conversion(reported, traded, apikey=""):
    if not reported or not traded or reported == traded:
        return None

    # Caller-supplied FMP quotes stay scoped to the caller's existing FMP cache.
    if apikey:
        from modeling.data import fetch_forex_data
        quotes = fetch_forex_data(apikey)
        direct = _positive(quotes.get(f"{reported}/{traded}"))
        inverse = _positive(quotes.get(f"{traded}/{reported}"))
        if direct or inverse:
            return direct or 1 / inverse

    # A currency pair is independent of ticker. Use the same observation in
    # both directions and in DCF, WACC, Buffett and MCP. No keys on disk.
    base, quote = sorted((reported, traded))
    key = f"fx:v1:{base}:{quote}"
    with _locks[hash(key) % len(_locks)]:
        rate = _positive(cache.get(key))
        if rate is None:
            disk = persistent_cache.get_with_age(key)
            if disk:
                value, age = disk
                if age < _TTL:
                    rate = _positive(value)
                    if rate:
                        cache.put(key, rate, ttl=_TTL - age)
        if rate is None:
            rate = _public_quote(reported, traded)
            if rate is None:
                return None
            if reported != base:
                rate = 1 / rate
            cache.put(key, rate, ttl=_TTL)
            persistent_cache.put(key, rate, _TTL)
        return rate if reported == base else 1 / rate
