"""Offline regression checks for portfolio request sharing and cache boundaries."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.routers import portfolio as api
from backend.services import portfolio_db as db, portfolio_fmp as profiles


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = str(tmp_path / "book.db")
    monkeypatch.setattr(db, "PORTFOLIOS", [])
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setenv("FMP_API_KEY", "")
    db.init_db(path)
    with db.get_conn(path) as conn:
        for broker in ["B", "C"]:
            db.upsert_position(conn, "EX", broker, "美股", broker, "USD", 2, 3)
    return path


def test_industry_negative_cache_retries_after_cooldown(ledger, monkeypatch):
    monkeypatch.setattr(profiles, "FMP_API_KEY", "")
    fetch = Mock(return_value=("", ""))
    monkeypatch.setattr(profiles, "_yfinance_fallback", fetch)
    profiles.fetch_all_industries(["EX", "EX"], ledger)
    profiles.fetch_all_industries(["EX"], ledger)
    assert fetch.call_count == 1
    with db.get_conn(ledger) as conn:
        conn.execute("UPDATE industry_cache SET fetched_at=datetime('now','localtime','-1 hour')")
    fetch.return_value = ("Tech", "Software")
    assert profiles.fetch_all_industries(["EX"], ledger)["EX"] == fetch.return_value
    assert fetch.call_count == 2


def test_event_cache_per_holdings_and_source(ledger, monkeypatch):
    events = getattr(api, "portfolio_events", api)
    fetch = Mock(return_value=[])
    monkeypatch.setattr(events, "_fmp_get", fetch)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        assert client.get("/news").json() == []
        for key in ["test-one", "test-one", "test-two"]:
            assert client.get("/news", headers={"X-FMP-Key": key}).status_code == 200
        assert fetch.call_count == 2
        assert fetch.call_args.args[2].count("EX") == 1
        with db.get_conn(ledger) as conn:
            db.upsert_position(conn, "NEW", "New", "美股", "B", "USD", 2, 3)
        assert client.get("/news?apikey=test-two").status_code == 200
        assert fetch.call_count == 3 and "NEW" in fetch.call_args.args[2]


def test_concurrent_event_fetch(ledger, monkeypatch):
    events = getattr(api, "portfolio_events", api)
    entered, release = Event(), Event()
    def slow(*args):
        entered.set()
        assert release.wait(4)
        return []
    fetch = Mock(side_effect=slow)
    monkeypatch.setattr(events, "_fmp_get", fetch)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(api.portfolio_news, "test", "local")
        assert entered.wait(3)
        second = pool.submit(api.portfolio_news, "test", "local")
        release.set()
        assert first.result() == second.result() == []
    assert fetch.call_count == 1


def test_fx_impact_only_fetches_required_history(ledger, monkeypatch):
    service = getattr(api, "portfolio_benchmarks", api)
    fetch = Mock(return_value=[("2023-01-01", 7)])
    monkeypatch.setattr(service, "_fx_history", fetch)
    year = api.book_day().year
    with db.get_conn(ledger) as conn:
        for day in [2, 3]:
            db.upsert_snapshot(conn, f"{year}-01-0{day}", 100,100,100,0,0,0,
                               capital=100, units=100, unit_nav=1, market_data='{"美股":100}')
    assert api.get_fx_impact("local")["fx_pp"] == 0
    assert [c.args[0] for c in fetch.call_args_list] == ["USD"]


def test_industry_backfill_does_not_block_quotes(ledger, monkeypatch):
    from fastapi import BackgroundTasks
    import asyncio

    with db.get_conn(ledger) as conn:
        conn.execute("INSERT INTO industry_cache(ticker,sector,industry,fetched_at) "
                     "VALUES ('OLD','Tech','Software','2026-01-01 00:00:00')")
    backfill = Mock()
    monkeypatch.setattr(profiles, "_fetch_uncached", backfill)
    jobs = BackgroundTasks()
    result = profiles.fetch_all_industries(["OLD", "EX", "EX", "QQQ"], ledger, background=jobs)
    assert result["OLD"] == ("Tech", "Software")
    assert result["QQQ"][0] == "ETF"
    backfill.assert_not_called()
    backfill.return_value = ("Tech", "Hardware")
    asyncio.run(jobs())
    backfill.assert_called_once_with("EX", ledger)
