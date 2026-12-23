"""/portfolio/benchmarks caching contract.

The chart froze on 2026-08-28 for five days: Yahoo throttled the concurrent
downloads a page load fires, every series was quietly backfilled from
`lastgood`, and the backfilled response was then treated as complete —
cached for the full TTL and written back to lastgood with a fresh 7-day
expiry. These tests pin the three rules that broke the ratchet.

Run: .venv/bin/python -m pytest backend/tests/ -q
"""
import datetime as dt
import sys
import types

import pandas as pd
import pytest

from backend.services import portfolio_benchmarks as P

REAL_TENCENT = P._tencent_csi_closes
NAMES = ["CSI 300", "S&P 500", "Nasdaq 100", "Hang Seng"]


class FakeCache:
    """Stand-in for persistent_cache: records the TTL each key was put with."""

    def __init__(self):
        self.data: dict[str, tuple] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key):
        return self.data.get(key)

    def get_with_age(self, key):
        return (self.data[key], 0) if key in self.data else None

    def put(self, key, value, ttl):
        self.data[key] = value
        self.ttls[key] = ttl

    def delete(self, key):
        self.data.pop(key, None)


def _closes(ticker, last_date, n=5):
    """A MultiIndex close frame shaped like yf.download's output."""
    idx = pd.bdate_range(end=pd.Timestamp(last_date), periods=n)
    return pd.DataFrame({("Close", ticker): range(100, 100 + n)}, index=idx)


def _series(last_date, n=5):
    """A benchmark series as the endpoint returns it (CNY rows)."""
    idx = pd.bdate_range(end=pd.Timestamp(last_date), periods=n)
    return [{"date": d.strftime("%Y-%m-%d"), "close": 100.0} for d in idx]


def _bday(date):
    """The last business day at or before `date`, as an ISO string.

    _closes and _series index on business days, so a calendar date that falls
    on a weekend silently becomes the Friday before it. Every date these tests
    assert on goes through here, or the suite fails on Sundays and Mondays.
    """
    return pd.bdate_range(end=pd.Timestamp(date), periods=1)[-1].strftime("%Y-%m-%d")


def _prev_bday(date):
    """The business day strictly before `date` — one session stale."""
    return (pd.Timestamp(date) - pd.offsets.BDay(1)).strftime("%Y-%m-%d")


@pytest.fixture
def env(monkeypatch):
    """Fake yfinance + fake cache; FX conversion stubbed to 1:1."""
    cache = FakeCache()
    monkeypatch.setattr(P, "_tencent_csi_closes", lambda start, end: None)
    # The endpoint does `from backend import persistent_cache as pc` inside the
    # function body, which resolves via the package attribute when the module
    # has already been imported and via sys.modules when it has not — another
    # test importing it first would otherwise silently hand the real on-disk
    # cache to these tests. Cover both paths.
    import backend
    monkeypatch.setattr(backend, "persistent_cache", cache, raising=False)
    monkeypatch.setitem(sys.modules, "backend.persistent_cache", cache)
    monkeypatch.setattr(P, "_fx_history", lambda ccy, start: [("1970-01-01", 1.0)])
    fail: set[str] = set()
    today = _bday(dt.date.today())

    def download(ticker, **kw):
        if ticker in fail:
            return pd.DataFrame()
        return pd.concat([_closes(ticker, "2026-03-06", 1), _closes(ticker, today)])

    monkeypatch.setitem(sys.modules, "yfinance",
                        types.SimpleNamespace(download=download))
    return types.SimpleNamespace(cache=cache, fail=fail, today=today)


def test_all_series_fresh_cached_for_full_ttl(env):
    out = P.get_benchmarks(start="2026-03-07")
    assert sorted(out) == sorted(NAMES)
    assert env.cache.ttls["benchmarks_cny:2026-03-07"] == 600


def test_backfilled_response_is_not_treated_as_complete(env):
    """A stale fill must shorten the TTL so the next request retries."""
    yesterday = _prev_bday(env.today)
    env.cache.put("benchmarks_cny_lastgood:2026-03-07",
                  {"Nasdaq 100": _series(yesterday)}, ttl=7 * 86400)
    env.fail.update({"^NDX", "QQQ"})

    out = P.get_benchmarks(start="2026-03-07")

    assert out["Nasdaq 100"][-1]["date"] == yesterday  # gap filled
    assert env.cache.ttls["benchmarks_cny:2026-03-07"] == 120  # but not "complete"
    # lastgood keeps the fallback and gains the series we did fetch
    lastgood = env.cache.data["benchmarks_cny_lastgood:2026-03-07"]
    assert lastgood["Nasdaq 100"][-1]["date"] == yesterday
    assert lastgood["Hang Seng"][-1]["date"] == env.today


def test_lastgood_older_than_the_cap_is_dropped_not_drawn(env):
    """Past the cap the copy is a wrong answer, not a gap-filler.

    The frontend truncates the portfolio line to the benchmark's last close,
    so a frozen index freezes the whole comparison — a missing line is the
    honest failure mode.
    """
    ancient = (dt.date.today()
               - dt.timedelta(days=P._LASTGOOD_MAX_AGE_DAYS + 2)).isoformat()
    env.cache.put("benchmarks_cny_lastgood:2026-03-07",
                  {"Nasdaq 100": _series(ancient)}, ttl=7 * 86400)
    env.fail.update({"^NDX", "QQQ"})

    out = P.get_benchmarks(start="2026-03-07")

    assert "Nasdaq 100" not in out
    assert sorted(out) == sorted(n for n in NAMES if n != "Nasdaq 100")


def test_concurrent_callers_fetch_once(env, monkeypatch):
    """The single-flight lock is what keeps Yahoo from throttling us."""
    import threading

    calls = []
    real = sys.modules["yfinance"].download

    def counting(ticker, **kw):
        calls.append(ticker)
        return real(ticker, **kw)

    monkeypatch.setitem(sys.modules, "yfinance",
                        types.SimpleNamespace(download=counting))
    threads = [threading.Thread(target=P.get_benchmarks, args=("2026-03-07",))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 4 indices downloaded once, plus the 510300 staleness probe at most
    assert len(calls) <= 5


def test_single_current_quote_triggers_alternate_index(env, monkeypatch):
    key = "benchmarks_cny:2026-03-07"
    one = _series(env.today, 1)
    env.cache.put(key, {"CSI 300": one}, ttl=600)
    yahoo = sys.modules["yfinance"]
    original = yahoo.download
    calls = []

    def download(ticker, **kwargs):
        calls.append(ticker)
        if ticker == "000300.SS":
            return _closes(ticker, env.today, 1)
        return original(ticker, **kwargs)

    monkeypatch.setattr(yahoo, "download", download)
    rows = P.get_benchmarks(start="2026-03-07")["CSI 300"]
    assert rows[0]["date"] == "2026-03-06"
    assert rows[-1]["date"] == env.today
    assert "399300.SZ" in calls and "510300.SS" not in calls


def test_truncated_history_cannot_poison_lastgood(env, monkeypatch):
    yahoo = sys.modules["yfinance"]
    original = yahoo.download

    def download(ticker, **kwargs):
        if ticker in {"000300.SS", "399300.SZ", "510300.SS"}:
            return _closes(ticker, env.today)  # several rows but no March base
        return original(ticker, **kwargs)

    monkeypatch.setattr(yahoo, "download", download)
    key = "benchmarks_cny_lastgood:2026-03-07"
    env.cache.put(key, {"CSI 300": _series(env.today, 1)}, ttl=600)
    assert "CSI 300" not in P.get_benchmarks(start="2026-03-07")
    assert "CSI 300" not in env.cache.get(key)
    assert env.cache.ttls["benchmarks_cny:2026-03-07"] == 120


def test_etf_fallback_uses_one_instrument_for_whole_window(env, monkeypatch):
    yahoo = sys.modules["yfinance"]
    original = yahoo.download

    def download(ticker, **kwargs):
        frame = original(ticker, **kwargs)
        if ticker in {"000300.SS", "399300.SZ"}:
            return frame.tail(1)
        return frame / 100 if ticker == "510300.SS" else frame

    monkeypatch.setattr(yahoo, "download", download)
    rows = P.get_benchmarks(start="2026-03-07")["CSI 300"]
    assert rows[0] == {"date": "2026-03-06", "close": 1.0}
    assert rows[-1] == {"date": env.today, "close": 1.04}


def test_independent_index_history_is_used_when_yahoo_returns_one_quote(env, monkeypatch):
    import requests
    from unittest.mock import Mock

    yahoo = sys.modules["yfinance"]
    original = yahoo.download

    def download(ticker, **kw):
        if ticker == "000300.SS":
            return _closes(ticker, env.today, 1)
        assert ticker not in {"399300.SZ", "510300.SS"}
        return original(ticker, **kw)

    def history(url, params, timeout):
        symbol, interval, first, last, *_ = params["param"].split(",")
        assert symbol == "sh000300" and interval == "day"
        rows = [["2023-07-14", "3904.60", "3899.10"]]
        for date, close in [("2026-03-06", "4660.44"), (env.today, "3958.29")]:
            if first <= date <= last:
                rows.append([date, "3931.47", close])
        return Mock(json=lambda: {"data": {"sh000300": {"day": rows}}})

    monkeypatch.setattr(requests, "get", history)
    monkeypatch.setattr(yahoo, "download", download)
    monkeypatch.setattr(P, "_tencent_csi_closes", REAL_TENCENT)
    rows = P.get_benchmarks(start="2026-03-06")["CSI 300"]
    assert rows == [{"date": "2026-03-06", "close": 4660.44},
                    {"date": env.today, "close": 3958.29}]


@pytest.fixture
def dec22(env, monkeypatch):
    """The US daily bars stop on Monday but the regular close is Tuesday."""
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(P, "book_day", lambda: dt.date(2026, 12, 23))
    monkeypatch.setattr(P, "_fx_history", lambda ccy, start: [
        ("2026-02-24", 6.8), ("2026-12-22", 7.0)] if ccy == "USD" else [("2026-02-24", 0.9)])
    yahoo = sys.modules["yfinance"]
    stamp = dt.datetime(2026, 12, 22, 17, 15, tzinfo=ZoneInfo("America/New_York"))
    meta = dict(symbol="^NDX", currency="USD", instrumentType="INDEX",
                regularMarketTime=stamp.timestamp(), regularMarketPrice=111.0)

    def download(ticker, **kw):
        last = "2026-12-21" if ticker == "^NDX" else "2026-12-22"
        return pd.concat([_closes(ticker, "2026-03-06", 1), _closes(ticker, last)])

    monkeypatch.setattr(yahoo, "download", download)
    monkeypatch.setattr(yahoo, "Ticker", lambda sym: types.SimpleNamespace(history_metadata=meta), raising=False)
    return meta


def test_recover_ndx_dated_regular_close_in_cny(env, dec22):
    rows = P.get_benchmarks("2026-03-06")["Nasdaq 100"]
    assert rows[-1] == {"date": "2026-12-22", "close": 777.0}
    assert rows[-2]["date"] == "2026-12-21"
    assert env.cache.ttls["benchmarks_cny:2026-03-06"] == 600


@pytest.mark.parametrize("bad", [dict(symbol="QQQ"), dict(currency="HKD"), dict(instrumentType="ETF"),
    dict(regularMarketPrice=float("nan")), dict(regularMarketPrice=0), dict(regularMarketTime=0),
    dict(regularMarketTime=dt.datetime(2026,12,22,19,tzinfo=dt.timezone.utc).timestamp()),
    dict(regularMarketTime=dt.datetime(2026,12,23,22,tzinfo=dt.timezone.utc).timestamp())])
def test_missing_close_stays_partial_for_invalid_metadata(env, dec22, bad):
    dec22.update(bad)
    rows = P.get_benchmarks("2026-03-06")["Nasdaq 100"]
    assert rows[-1]["date"] == "2026-12-21"
    assert env.cache.ttls["benchmarks_cny:2026-03-06"] == 120


def test_shorter_history_does_not_overwrite_more_recent_complete_window(env, dec22):
    key = "benchmarks_cny_lastgood:2026-03-06"
    prior = _series("2026-03-06", 1) + _series("2026-12-22")
    env.cache.put(key, {"Nasdaq 100": prior}, ttl=86400)
    dec22.clear()
    rows = P.get_benchmarks("2026-03-06")["Nasdaq 100"]
    assert rows == prior
    assert env.cache.get(key)["Nasdaq 100"] == prior
    assert env.cache.ttls["benchmarks_cny:2026-03-06"] == 120


def test_cached_response_missing_settled_date_retries_after_two_minutes(env, dec22, monkeypatch):
    old = {k: _series("2026-03-06", 1) + _series("2026-12-21") for k in NAMES}
    monkeypatch.setattr(env.cache, "get_with_age", lambda _: (old, 121))
    assert P.get_benchmarks("2026-03-06")["Nasdaq 100"][-1]["date"] == "2026-12-22"
