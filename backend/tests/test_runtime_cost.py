"""Resource regressions. Use synthetic data, no upstream calls or real ledgers."""
import gc
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from backend import data_cache as dc
from backend.routers import stock
from modeling import dcf


@pytest.fixture
def memory(monkeypatch):
    monkeypatch.setattr(dc, "_cache", {})
    monkeypatch.setattr(dc, "_neg_profiles", {})
    monkeypatch.setattr(dc.persistent_cache, "put", lambda *args: None)


def test_enriched_writes_stay_bounded_under_concurrency(memory):
    def save(i):
        dc.update_profile_cache(str(i), {"price": i + 1})
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(save, range(1000)))
    assert 0 < len(dc._cache) <= dc._MAX_CACHE_ENTRIES


def test_lock_survives_eviction_but_not_unused_symbols(memory):
    held = dc._get_lock("profile:T")
    dc.update_profile_cache("T", {"price": 5})
    for i in range(dc._MAX_CACHE_ENTRIES * 2):
        dc.update_profile_cache(str(i), {"price": 5})
        dc._get_lock(f"failed:{i}")
    gc.collect()
    assert dc._get_lock("profile:T") is held
    assert "failed:0" not in dc._locks


def test_idle_cleanup_obeys_entry_ttls(memory, monkeypatch):
    monkeypatch.setattr(dc, "time", Mock(monotonic=lambda: 10000))
    dc._cache.update({"T:annual": (9600, {}), "profile:T": (9600, {}),
                      "beta:T": (1, 1.0), "T:quarter": (9000, dc._NO_DATA),
                      "U:annual:dual": (9600, dc._NO_DATA)})
    dc._neg_profiles["profile:X"] = (9600, {})
    dc.expire_idle_entries()
    assert set(dc._cache) == {"profile:T", "beta:T", "T:quarter"}
    assert not dc._neg_profiles


@pytest.mark.parametrize("reported,fx,expected", [
    ("USD", None, 0), ("CAD", .75, 0), ("CAD", None, 1),
])
def test_wacc_only_fetches_fx_when_needed(monkeypatch, reported, fx, expected):
    quotes = Mock(return_value={"USD/CAD": 1 / .75})
    monkeypatch.setattr(dcf, "fetch_forex_data", quotes)
    monkeypatch.setattr(dcf, "fetch_market_risk_premium", lambda key: {"United States": 5})
    profile = {"country": "US", "currency": "USD", "marketCap": 3_000_000}
    base = {"Reported Currency": reported, "(+) Total Debt": 1}
    _, _, details = dcf.calculate_wacc(base, profile, "", verbose=False, forex_rate=fx)
    assert quotes.call_count == expected
    assert dict(details)["Debt weighting"] == ("25.0%" if reported == "USD" else "20.0%")


def test_search_preserves_priority_and_deduplicates(monkeypatch):
    monkeypatch.setattr(stock, "_get_a_share_list", lambda: [("600519", "贵州茅台")])
    def search(q):
        return [r.symbol for r in stock.search_stocks(q, "", 8)]
    assert search(" aaPl ")[0] == "AAPL"
    assert search("0700")[0] in {"0700.HK", "00700.HK"}
    assert search("茅台")[0] == "600519.SS"
    hits = search("600519")
    assert hits[0] == "600519.SS" and hits.count("600519.SS") == 1


def test_railway_first_search_uses_snapshot_while_refreshing_once(monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "test")
    monkeypatch.setattr(stock, "_a_share_cache", None)
    monkeypatch.setattr(stock, "_ticker_cache", [("600519.SS", "贵州茅台", "SSE")])
    started, release = threading.Event(), threading.Event()

    def fetch():
        started.set()
        release.wait(3)
        return [("600519", "updated")]

    source = Mock(side_effect=fetch)
    monkeypatch.setattr(stock, "_fetch_a_shares", source)
    try:
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: dict(stock._get_a_share_list()), range(10)))
        assert started.wait(1) and source.call_count == 1
        assert all(row["600519"] == "贵州茅台" for row in results)
        assert stock._a_share_name_zh("600519.SS") == "贵州茅台"
    finally:
        release.set()
        for thread in threading.enumerate():
            if thread.name == "a-share-refresh":
                thread.join(timeout=3)
    assert stock._a_share_name_zh("600519.SS") == "updated"


def test_profile_retries_share_yahoo_fallback(monkeypatch):
    from backend import cache
    monkeypatch.setattr(cache, "_store", {})
    provider = Mock()
    provider.Ticker.return_value.info = {}
    monkeypatch.setitem(sys.modules, "yfinance", provider)
    monkeypatch.setattr(stock, "cached_get_profile", lambda *a: {"price": 0})
    monkeypatch.setattr(stock, "update_profile_cache", lambda *a: None)

    def request(_):
        with pytest.raises(stock.HTTPException) as exc:
            stock.get_profile("0700.HK", "")
        assert exc.value.status_code == 404

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(request, range(8)))
    assert provider.Ticker.call_count == 1

    # The cooldown applies only to the fallback. Recovered primary data wins.
    monkeypatch.setattr(stock, "cached_get_profile", lambda *a: {"price": 15, "companyName": "Example"})
    assert stock.get_profile("0700.HK", "").price == 15
    assert provider.Ticker.call_count == 1


def test_fallback_retry_after_cooldown(monkeypatch):
    from backend import cache
    monkeypatch.setattr(cache, "_store", {})
    provider = Mock()
    provider.Ticker.side_effect = [TimeoutError, Mock(info={"currentPrice": 15, "large": [1, 2]})]
    monkeypatch.setitem(sys.modules, "yfinance", provider)
    clock = Mock(return_value=100)
    monkeypatch.setattr(cache, "time", Mock(monotonic=clock))
    assert dc.get_yahoo_profile_info("0700.HK") == {}
    assert dc.get_yahoo_profile_info("0700.HK") == {}
    clock.return_value = 116
    cache.expire_idle_entries()
    assert not cache._store
    assert dc.get_yahoo_profile_info("0700.HK") == {"currentPrice": 15}
    assert provider.Ticker.call_count == 2
