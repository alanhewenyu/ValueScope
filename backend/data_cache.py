# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""Cached wrappers for expensive data fetches (financials, company profile).

Uses per-ticker locks so concurrent requests for the same ticker wait for
the first fetch to complete, then all share the cached result.
"""

import copy
import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from weakref import WeakValueDictionary

from backend import cache, persistent_cache

logger = logging.getLogger("valuescope.data_cache")

_cache: dict[str, tuple[float, dict]] = {}
# Holders and waiters retain their lock even if the cached data is evicted.
# Failed fetches and abandoned symbols leave no permanent lock entries.
_locks = WeakValueDictionary()
_global_lock = threading.Lock()
_TTL = 300  # 5 minutes
_PROFILE_TTL = 600  # 10 minutes
_BETA_TTL = 86400  # 24 hours — beta barely changes day-to-day
# Small hot layer only — the SQLite disk cache (persistent_cache) serves
# misses in ~10-20ms, so a big in-memory cache just burns Railway GB-minutes.
# Financial dicts hold multiple DataFrames (MBs each); 100 entries ≈ hundreds
# of MB once crawlers sweep the 10k-page sitemap.
_MAX_CACHE_ENTRIES = 24

# Persistent (SQLite) TTLs — the warm layer that survives restarts.
# Financial statements change quarterly; a day-old copy beats a 5-20s cold fetch.
_DISK_FIN_TTL = 86400        # 24 hours
_DISK_PROFILE_TTL = 86400    # Retention, not freshness — see _DISK_PROFILE_FRESH.
_DISK_PROFILE_FRESH = 3600   # 1 hour. Past this the entry is served immediately
                             # and refreshed in the background: the price stays
                             # about as current as the old hard 1h expiry gave us,
                             # but an aging profile can never force a crawler hit
                             # into a cold fetch — which is what left stock pages
                             # rendering as empty shells and got 983 of them
                             # classified as Soft 404.
_DISK_BETA_TTL = 7 * 86400   # 7 days

# Negative cache: a failed financials fetch (delisted ticker, no data at the
# source) is otherwise retried by every endpoint on every page visit — one
# crawler hit on a dead ticker triggered ~6 full yfinance/akshare fetch
# attempts (2026-07-20 OOM incident). Failures are remembered briefly so the
# burst collapses to one attempt; kept short in case the failure was transient.
_NO_DATA = "__NO_DATA__"     # marker value in the in-memory cache
_HK_MISS_TTL = 300
_NEG_TTL = 1800              # 30 min in memory
_DISK_NEG_TTL = 6 * 3600     # 6 hours on disk (survives worker recycling)

# Incomplete profiles (dead ticker, or quote source down) are deliberately
# not cached in the main layers so a healthy source retries soon — but each
# retry costs a ~1s upstream probe, and one crawler page-visit fires ~6 of
# them. Short-lived side cache: within the TTL, callers get the same
# incomplete profile back without a new probe.
_NEG_PROFILE_TTL = 300       # 5 min — matches the main _TTL retry cadence
_neg_profiles: dict[str, tuple[float, dict]] = {}
_MAX_NEG_PROFILES = 64


def _entry_ttl(key, value):
    if key.startswith("profile:"):
        return _PROFILE_TTL
    if key.startswith("beta:"):
        return _BETA_TTL
    if value == _NO_DATA:
        return _HK_MISS_TTL if key.endswith(":dual") else _NEG_TTL
    return _TTL


def _expire_locked(now):
    for key, (ts, value) in list(_cache.items()):
        if now - ts >= _entry_ttl(key, value):
            del _cache[key]
    for key, (ts, _) in list(_neg_profiles.items()):
        if now - ts >= _NEG_PROFILE_TTL:
            del _neg_profiles[key]


def expire_idle_entries():
    """The hot layer may sit idle long after the 5-minute financial TTL."""
    with _global_lock:
        _expire_locked(time.monotonic())


def _remember(key, value):
    # Copying DataFrames, disk I/O and upstream calls all stay outside this lock.
    with _global_lock:
        now = time.monotonic()
        _neg_profiles.pop(key, None)
        _cache[key] = (now, value)
        if len(_cache) > _MAX_CACHE_ENTRIES:
            _expire_locked(now)
            if len(_cache) > _MAX_CACHE_ENTRIES:
                oldest = sorted(_cache, key=lambda k: _cache[k][0])
                for k in oldest[:len(oldest) // 4 or 1]:
                    del _cache[k]


def _has_valid_price(profile) -> bool:
    """True if the profile carries a usable quote (price > 0, not NaN).

    A failed akshare/Sina quote fetch produces price=0 profiles; caching those
    poisons WACC (equity weight 0) and shows ¥0.00 on stock pages until TTL.
    """
    if not profile:
        return False
    try:
        price = float(profile.get('price') or 0)
    except (TypeError, ValueError):
        return False
    return price == price and price > 0  # NaN-safe


def _get_lock(key: str) -> threading.Lock:
    with _global_lock:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def _neg_cache_key(cache_key, ticker, apikey):
    """Where a failed fetch is remembered.

    A-share and HK data needs no key, so a failure there is about the
    ticker. US/JP data comes from FMP, where a failure is often about the
    key (none, invalid, over quota); remembering it per ticker would serve
    a caller with a working key the failure of an earlier keyless one.
    """
    from modeling.data import is_a_share, is_hk_stock
    if is_a_share(ticker) or is_hk_stock(ticker):
        return cache_key
    digest = hashlib.sha256((apikey or "").encode()).hexdigest()[:12]
    return f"{cache_key}:k{digest}"


def get_historical_financials(ticker, period, apikey, historical_periods):
    """Fetch financials with per-ticker locking + caching + freshness check.

    If multiple threads request the same ticker concurrently, only the first
    one fetches; the rest wait and get the cached result.
    """
    from modeling.data import is_hk_stock
    hk_annual = period == "annual" and is_hk_stock(ticker)
    disk_key = f"fin:{ticker}:{period}" + (":reports-v2" if hk_annual else "")
    # The old six-hour miss could outlive a provider outage or this rollout.
    miss_ttl = _HK_MISS_TTL if hk_annual else _NEG_TTL
    cache_key = f"{ticker}:{period}"

    def _memory_hit(entry):
        """Valid-entry check covering both real data and the negative marker."""
        if not entry:
            return None
        age = time.monotonic() - entry[0]
        if entry[1] == _NO_DATA:
            return (None,) if age < miss_ttl else None
        return (copy.deepcopy(entry[1]),) if age < _TTL else None

    neg_key = _neg_cache_key(cache_key, ticker, apikey)

    if hk_annual:
        neg_key = f"{neg_key}:dual"

    def _hit():
        return _memory_hit(_cache.get(cache_key)) or _memory_hit(_cache.get(neg_key))

    # Fast path: cache hit (no lock needed)
    hit = _hit()
    if hit:
        return hit[0]

    # Slow path: acquire per-ticker lock so only one thread fetches
    lock = _get_lock(cache_key)
    with lock:
        # Double-check after acquiring lock (another thread may have populated cache)
        hit = _hit()
        if hit:
            return hit[0]

        # Warm layer: disk cache survives restarts and covers cold tickers
        disk = persistent_cache.get(disk_key)
        if disk is not None and (not hk_annual or disk.get("_recheck_at", 0) > time.time()):
            _remember(cache_key, copy.deepcopy(disk))
            return disk

        # Negative disk cache: recent failed fetch — don't hammer the source
        if disk is None and persistent_cache.get(f"finneg:{neg_key}") is not None:
            _remember(neg_key, _NO_DATA)
            return None

        from modeling.data import get_historical_financials as _raw
        from backend.fetch_guard import fetch_slot

        # Bound concurrent real fetches (freshness check also hits akshare) so
        # a burst of slow A-share fetches can't saturate the thread pool.
        with fetch_slot():
            if hk_annual:
                from functools import partial
                from backend.hk_reports import latest
                data = latest(partial(_raw, ticker, period, apikey, historical_periods), ticker, disk)
            else:
                data = _raw(ticker, period, apikey, historical_periods)
            if data is not None and period == "annual" and not hk_annual:
                try:
                    from modeling.freshness import check_data_freshness
                    data, freshness_info = check_data_freshness(ticker, data, apikey)
                    data["_freshness_info"] = freshness_info
                except Exception:
                    data["_freshness_info"] = {"is_stale": False, "data_source": "api"}

        if data is not None:
            _remember(cache_key, copy.deepcopy(data))
            # Retained copies must expire on the original deadline even during an outage.
            if data is not disk:
                persistent_cache.put(disk_key, data, _DISK_FIN_TTL)
        else:
            # Remember the failure so the other endpoints serving this page
            # visit (and the crawler's next sweep) don't repeat the fetch.
            _remember(neg_key, _NO_DATA)
            persistent_cache.put(f"finneg:{neg_key}", True, miss_ttl if hk_annual else _DISK_NEG_TTL)

        return data


def get_beta(ticker):
    """Cached beta calculation with 24h TTL.

    Beta uses 3 years of daily data and barely changes day-to-day.
    Separate cache avoids recomputing on every profile refresh.
    """
    cache_key = f"beta:{ticker}"

    cached = _cache.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < _BETA_TTL:
        return cached[1]

    lock = _get_lock(cache_key)
    with lock:
        cached = _cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < _BETA_TTL:
            return cached[1]

        disk = persistent_cache.get(cache_key)
        if disk is not None:
            _remember(cache_key, disk)
            return disk

        from modeling.data import _calculate_beta_akshare
        beta = _calculate_beta_akshare(ticker)
        _remember(cache_key, beta)
        persistent_cache.put(cache_key, beta, _DISK_BETA_TTL)
        return beta


_refreshing: set[str] = set()
_refreshing_lock = threading.Lock()
# A crawler sweeping thousands of aging tickers must not translate into
# thousands of threads. Skipped refreshes are harmless: the entry stays served
# and the next visitor schedules it again.
_MAX_CONCURRENT_REFRESH = 4


def _schedule_profile_refresh(ticker, apikey=''):
    """Refresh an aging profile off the request path, one worker per ticker.

    The caller has already been served the stale copy, so this only has to
    replace it before the next visitor — never block anyone.
    """
    with _refreshing_lock:
        if ticker in _refreshing or len(_refreshing) >= _MAX_CONCURRENT_REFRESH:
            return
        _refreshing.add(ticker)

    def _run():
        try:
            get_company_profile(ticker, apikey, _force=True)
        except Exception as e:
            # The stale entry stays valid until _DISK_PROFILE_TTL, so a failed
            # refresh costs freshness, not availability.
            logger.debug("Background profile refresh failed for %s: %s: %s",
                         ticker, type(e).__name__, e)
        finally:
            with _refreshing_lock:
                _refreshing.discard(ticker)

    threading.Thread(target=_run, daemon=True,
                     name=f"profile-refresh-{ticker}").start()


def get_company_profile(ticker, apikey='', _force=False):
    """Cached wrapper for fetch_company_profile + beta + enrichment.

    Multiple endpoints (wacc, buffett, scores, dcf) all need the same profile.
    This ensures only one network request per ticker.

    For A-shares, profile fetch and beta calculation run in parallel
    (~3s each → ~3s total instead of ~6s serial).

    `_force` skips every cache tier and refetches; it is how the background
    refresh replaces an aging entry, and is not part of the public contract.
    """
    cache_key = f"profile:{ticker}"

    if not _force:
        cached = _cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < _PROFILE_TTL:
            return copy.deepcopy(cached[1])

        neg = _neg_profiles.get(cache_key)
        if neg and (time.monotonic() - neg[0]) < _NEG_PROFILE_TTL:
            return copy.deepcopy(neg[1])

    lock = _get_lock(cache_key)
    with lock:
        if not _force:
            cached = _cache.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < _PROFILE_TTL:
                return copy.deepcopy(cached[1])

            neg = _neg_profiles.get(cache_key)
            if neg and (time.monotonic() - neg[0]) < _NEG_PROFILE_TTL:
                return copy.deepcopy(neg[1])

        aged = None if _force else persistent_cache.get_with_age(cache_key)
        if aged is not None:
            disk, age = aged
            if _has_valid_price(disk):
                _remember(cache_key, copy.deepcopy(disk))
                if age >= _DISK_PROFILE_FRESH:
                    _schedule_profile_refresh(ticker, apikey)
                return disk
            # Poisoned entry (price=0 from a failed quote fetch) — drop it and
            # fall through to a fresh fetch instead of serving it until TTL.
            persistent_cache.delete(cache_key)

        from modeling.data import (
            fetch_company_profile as _raw_profile,
            _fill_profile_from_financial_data,
            is_a_share,
        )
        from backend.fetch_guard import fetch_slot

        _is_a = is_a_share(ticker)

        # Bound concurrent real fetches so a burst can't saturate the pool.
        with fetch_slot():
            if _is_a:
                # Parallelize profile API call + beta calculation
                # (profile uses Eastmoney, beta uses Sina — no rate-limit conflict)
                with ThreadPoolExecutor(max_workers=2) as ex:
                    fut_prof = ex.submit(_raw_profile, ticker, apikey)
                    fut_beta = ex.submit(get_beta, ticker)
                    profile = fut_prof.result()
                    profile["beta"] = fut_beta.result()
            else:
                profile = _raw_profile(ticker, apikey)

        # Enrich profile with financial data if available (skip the negative
        # marker — it's a plain string, not a financials dict)
        fin_key = f"{ticker}:annual"
        fin_cached = _cache.get(fin_key)
        if (fin_cached and fin_cached[1] != _NO_DATA
                and (time.monotonic() - fin_cached[0]) < _TTL):
            profile = _fill_profile_from_financial_data(profile, fin_cached[1])

        # Don't cache an obviously incomplete profile — happens when the quote
        # source (push2.eastmoney.com / Sina) is unreachable but datacenter-web
        # (financials) still works: missing shares for A/HK, or price=0 anywhere.
        # Skipping cache lets the next request retry; meanwhile callers should call
        # update_profile_cache() after enriching with financial_data to seed the cache.
        from modeling.data import is_a_share, is_hk_stock
        _needs_shares = is_a_share(ticker) or is_hk_stock(ticker)
        _incomplete = ((_needs_shares and not profile.get('outstandingShares'))
                       or not _has_valid_price(profile))
        if not _incomplete:
            _remember(cache_key, copy.deepcopy(profile))
            persistent_cache.put(cache_key, profile, _DISK_PROFILE_TTL)
        else:
            entry = (time.monotonic(), copy.deepcopy(profile))
            with _global_lock:
                _neg_profiles[cache_key] = entry
                if len(_neg_profiles) > _MAX_NEG_PROFILES:
                    oldest = min(_neg_profiles, key=lambda k: _neg_profiles[k][0])
                    del _neg_profiles[oldest]
        return profile


def get_yahoo_profile_info(ticker):
    """Coalesce the public A/HK fallback after a missing primary name or quote.

    A cold page can have several visitors even after one prefetch times out.
    Hold only the fields the profile uses, including short-lived empty results.
    The caller always checks primary data before consulting this fallback.
    """
    key = cache.make_key("yahoo-profile", ticker)
    with _get_lock(key):
        info = cache.get(key)
        if info is not None:
            return info
        try:
            import yfinance as yf
            raw = yf.Ticker(ticker).info or {}
            fields = ("longName", "shortName", "industry", "sector", "currentPrice",
                      "regularMarketPrice", "marketCap", "longBusinessSummary")
            info = {field: raw[field] for field in fields if field in raw}
        except Exception as exc:
            logger.warning("Yahoo profile unavailable for %s (%s)", ticker, type(exc).__name__)
            info = {}
        cache.put(key, info, ttl=15)
        return info


def update_profile_cache(ticker, profile):
    """Push an enriched profile back into the cache.

    Used when callers fetch profile + financials in parallel and then enrich
    profile with financial_data after both complete. Without this, the cache
    would hold the un-enriched (e.g. outstandingShares=0) version.
    """
    cache_key = f"profile:{ticker}"
    if not _has_valid_price(profile):
        # Enrichment filled shares/name but the quote is still missing — don't
        # persist a price=0 profile (it poisons WACC for the whole TTL). Drop
        # any existing entry so the next request refetches instead.
        with _global_lock:
            _cache.pop(cache_key, None)
        persistent_cache.delete(cache_key)
        return
    _remember(cache_key, copy.deepcopy(profile))
    persistent_cache.put(cache_key, profile, _DISK_PROFILE_TTL)
