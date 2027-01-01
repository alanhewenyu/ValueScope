"""Outage recovery must never turn cached marks into live returns."""
from datetime import date
import time

import pytest

from backend.services import portfolio_marks as marks, portfolio_prices as prices


@pytest.fixture
def holding(monkeypatch):
    monkeypatch.setattr(marks, 'book_day', lambda: date(2027, 1, 1))
    monkeypatch.setattr(prices, '_price_cache', {})
    return dict(ticker="EX", currency="USD")


def test_dated_estimate_never_renews_or_contaminates_live_cache(holding):
    cached = (17, 'USD', 16, time.time()-100, 'tencent_us_close', '2026-12-31', False)
    prices._price_cache["EX"] = cached
    mark = marks.mark(holding, {})
    assert mark['price'] == 17 and mark['price_date'] == '2026-12-31'
    assert mark['price_stale'] and mark['price_session'] is None
    assert marks.quality([mark], {})['cost_fallback_count'] == 0
    assert prices._price_cache["EX"] == cached
    assert not marks.mark(holding, {"EX": (18, "USD")})["price_stale"]


@pytest.mark.parametrize("index,bad", [
    (0, float("nan")), (0, 0), (1, "CNY"), (3, time.time()-73*3600),
    (3, time.time()+600), (5, None), (5, "2026-12-29"), (5, "2027-01-02"),
    (5, "bad"), (6, True),
])
def test_untrusted_cache_never_used(holding, index, bad):
    entry = [17, "USD", 16, time.time()-100, "domestic", "2026-12-31", False]
    entry[index] = bad
    prices._price_cache["EX"] = tuple(entry)
    assert marks.mark(holding, {})["price"] is None


def test_fmp_exception_does_not_log_credentials(caplog, monkeypatch):
    monkeypatch.setattr(prices, "_fx_cache", {})
    monkeypatch.setattr(prices, "FMP_API_KEY", "dummy")
    monkeypatch.setattr(prices, "_retry", lambda fn: None)
    def fail(*args, **kwargs):
        raise OSError("url?apikey=never-print-this")
    monkeypatch.setattr(prices, "_fetch_fmp_quote", fail)
    monkeypatch.setattr("requests.get", fail)
    assert prices.fetch_fx_rate("USD") is None
    assert "never-print-this" not in caplog.text
