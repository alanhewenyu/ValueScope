"""One quote quality policy for dashboard, performance and stress tests."""
from math import isfinite
from backend.services import portfolio_prices as prices
from datetime import date
from backend.services.portfolio_calendar import now_cn, book_day, close_day, previous_weekday


def _recent(asof, ticker):
    try:
        today = book_day()
        return close_day(previous_weekday(today), ticker) <= date.fromisoformat(asof) <= today
    except (ValueError, TypeError):
        return False


def mark(position, quotes):
    ticker = position["ticker"]
    value, currency = quotes.get(ticker, (None, None))
    missing = (value is None or not isfinite(value) or value <= 0
               or currency != position["currency"])
    stale = missing or prices.is_price_stale(ticker)
    asof = prices.get_price_as_of(ticker) if not missing else None
    if ticker not in quotes:
        cached = prices.last_dated_quote(ticker, position["currency"])
        if cached and _recent(cached[2], ticker):
            return {"price": cached[0], "price_stale": True, "price_date": cached[2],
                    "price_source": cached[1], "price_session": None, "price_delay_min": 0}
    if asof:
        stale |= not _recent(asof, ticker)
    return {
        "price": None if missing else value,
        "price_stale": stale,
        "price_date": asof,
        "price_source": None if missing else prices.get_price_source(ticker),
        "price_session": None if missing else prices.get_price_session(ticker),
        "price_delay_min": prices.get_price_delay_minutes(ticker),
    }


def quality(marks, fx):
    return {
        "valued_at": now_cn().isoformat(timespec="seconds"),
        "price_dates": sorted({m["price_date"] for m in marks if m["price_date"]}),
        "undated_price_count": sum(m["price"] is not None and not m["price_date"] for m in marks),
        "stale_price_count": sum(m["price_stale"] for m in marks),
        "cost_fallback_count": sum(m["price"] is None for m in marks),
        "cached_fx": getattr(fx, "fallback", []),
    }

def reference(ticker, market, day):
    if prices._FUND_CODE_RE.match(ticker):
        return prices.get_previous_close(ticker, day=day)
    # The NY overnight roll occurs after the Beijing ledger rolls. Do not
    # apply yesterday's move to today's book in the intervening hours.
    if market in ("US", "美股") and prices._us_day(prices._ny_now()) != day:
        return None
    return prices.get_previous_close(ticker)
