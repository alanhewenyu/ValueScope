"""Synthetic ledgers only. No broker calls, live prices or production databases."""
from datetime import date, datetime
from unittest.mock import Mock
import pytest
from backend.services import portfolio_db as db, portfolio_calendar as cal, portfolio_prices as quotes
from backend.services import ibkr_flex as flex
from backend.routers import portfolio as api


@pytest.fixture
def books(monkeypatch, tmp_path):
    paths = [str(tmp_path / f"{n}.db") for n in "ab"]
    monkeypatch.setattr(db, "DB_PATH", paths[0])
    monkeypatch.setattr(db, "PORTFOLIOS", list(zip("ab", paths)))
    monkeypatch.setenv("IBKR_FLEX_MAP", "a:X,b:Y")
    monkeypatch.setattr(cal, "now_cn", lambda: datetime(2026, 12, 30, 14, tzinfo=cal.CN))
    monkeypatch.setattr(db, "get_dcf_valuations", lambda: {})
    monkeypatch.setattr(quotes, "get_fx_rates", lambda **kw: {"CNY": 1, "USD": 7})
    monkeypatch.setattr(quotes, "refresh_all_prices", lambda **kw: {"T": (10, "CNY")})
    monkeypatch.setattr(quotes, "fetch_price", lambda *a, **kw: (10, "CNY"))
    monkeypatch.setattr(quotes, "get_previous_close", lambda t: 9)
    monkeypatch.setattr(flex, "fetch_statement", Mock(side_effect=AssertionError("unexpected Flex call")))
    for i, path in enumerate(paths):
        db.init_db(path)
        with db.get_conn(path) as c:
            db.upsert_cash(c, "B", "CNY", 1000 * (i + 1))
            c.execute("INSERT INTO industry_cache(ticker,sector) VALUES ('T','tech')")
            db.upsert_account_setting(c, "B", "cost", cost_method="average")
            db.upsert_position(c, "T", "Test", "A股", "B", "CNY", 10, 8)
            c.execute("UPDATE positions SET created_at='2025-01-01', updated_at='2026-12-20'")
            db.compute_capital(c, {"CNY": 1})
    return paths


def ticket(side="buy", qty=10, price=10, fee=0, before=10, cost=8, after=9, currency="CNY"):
    return api.TradeIn(ticker="T", name="Test", market="A股", broker="B", currency=currency,
        side=side, quantity=qty, price=price, fee=fee, cost_price=after, expected_qty=before,
        expected_cost=cost, fx=7 if currency=="USD" else 1, cash_currency=currency)


def test_switch_mid_quote(books, monkeypatch):
    def switch(**kw):
        db.set_active_portfolio(books[1])
        return {"T": (10, "CNY")}
    monkeypatch.setattr(quotes, "refresh_all_prices", switch)
    assert api.get_enriched_holdings("local")["summary"]["capital"] == 1080


@pytest.mark.parametrize("side,qty,price,fee,expected", [
    ("buy",10,10,0,10), ("buy",10,9.5,1,14), ("sell",4,11,1,13), ("sell",10,11,1,19)])
def test_daily(books, side, qty, price, fee, expected):
    api.book_trade(ticket(side,qty,price,fee), "local")
    assert api.get_enriched_holdings("local")["summary"]["daily_pnl_cny"] == expected


def statement(account="X", stale=False, day="2026-12-29"):
    return {"accounts": {account: dict(account=account, report_date=day, trade_count=0, positions=[],
        cash={"USD": 55}, cash_transactions=[dict(ticker="T", amount=1, currency="USD",
        date=day, type="Dividends", description="test")])}, "stale":stale}


@pytest.mark.parametrize("source", [statement("Y"), statement(stale=True), statement(day="2026-12-01"),
                                    statement(day="2027-01-01")])
def test_reject_unsafe_flex(books, monkeypatch, source):
    monkeypatch.setattr(flex, "fetch_statement", lambda: source)
    with db.get_conn() as c:
        result = flex.apply_diffs(c, [{"kind":"cash", "ticker":"USD"}])
        assert not result["applied"]
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='dividend_log'").fetchone()


def test_risk_discloses_cost(books, monkeypatch):
    monkeypatch.setattr(quotes, "refresh_all_prices", lambda **kw: {})
    monkeypatch.setattr(quotes, "fetch_price", lambda *a: (None,None))
    assert api.get_risk("local")["stale_price_count"] == 1


def morning(monkeypatch):
    from backend.services import portfolio_snapshot as s
    now = datetime(2027, 1, 1, 6, 2, tzinfo=cal.CN)
    monkeypatch.setattr(cal, "now_cn", lambda: now)
    monkeypatch.setattr(s, "_now_cn", lambda: now)
    monkeypatch.setattr(s, "fetch_fx_rate", lambda cur: None)
    monkeypatch.setattr(s, "_closing_prices", lambda positions,*a,**kw: [10]*len(positions))
    return s


@pytest.mark.parametrize("side,qty", [("buy",10),("sell",5),("sell",10)])
def test_rollover_trade(books, monkeypatch, side, qty):
    s = morning(monkeypatch)
    api.book_trade(ticket(side, qty), "local")
    assert s.take_snapshot() is None
    with db.get_conn() as c:
        assert not c.execute("SELECT 1 FROM daily_snapshots").fetchone()


def test_missing_fx(books, monkeypatch):
    s = morning(monkeypatch)
    with db.get_conn() as c:
        db.upsert_cash(c, "B", "USD", 10)
    monkeypatch.setattr(s, "_now_cn", lambda: datetime(2026,12,30,6,5,tzinfo=cal.CN))
    assert s.take_snapshot() is None


def client_for_books():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_concurrent_switch_and_explicit_writes(books, monkeypatch):
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor
    started, resume = Event(), Event()
    def refresh(**kwargs):
        started.set()
        assert resume.wait(5)
        assert db.current_path() == books[0]
        return {"T": (10, "CNY")}
    monkeypatch.setattr(quotes, "refresh_all_prices", refresh)
    with client_for_books() as client, ThreadPoolExecutor(max_workers=2) as pool:
        a,b = client.get("/portfolios").json()
        pending = pool.submit(client.get, "/holdings", params={"book": a["key"]})
        assert started.wait(5)
        try:
            assert client.post("/portfolios/switch?name=b").status_code == 200
        finally:
            resume.set()
        result = pending.result().json()
        assert result["summary"]["net_assets"] == result["risk"]["nav"] == 1100
        assert client.get("/cash").json()[0]["balance"] == 2000
        cash = dict(account="B",currency="CNY",balance=5)
        for url in ["/cash", "/cash?book=invalid"]:
            assert client.post(url, json=cash).status_code == 409
        assert client.post("/cash", params={"book":a["key"]}, json=cash).status_code == 200
        assert client.get("/cash", params={"book":a["key"]}).json()[0]["balance"] == 5
        assert client.get("/cash", params={"book":b["key"]}).json()[0]["balance"] == 2000
        assert client.get("/snapshots?limit=3660").status_code == 200
        assert client.get("/snapshots?limit=3661").status_code == 422


def test_change_during_quote_fails_closed(books, monkeypatch):
    def refresh(**kwargs):
        api.book_trade(ticket(), "local")
        return {"T": (10, "CNY")}
    monkeypatch.setattr(quotes, "refresh_all_prices", refresh)
    with client_for_books() as client:
        assert client.get("/holdings").status_code == 409


def test_new_roundtrip_and_fees(books):
    with db.get_conn() as c:
        c.execute("DELETE FROM positions")
    api.book_trade(ticket(before=0, price=8, fee=1, after=8.1), "local")
    assert api.get_enriched_holdings("local")["summary"]["daily_pnl_cny"] == 19
    api.book_trade(ticket("sell",10,11,2,cost=8.1), "local")
    result = api.get_enriched_holdings("local")
    assert result["summary"]["daily_pnl_cny"] == 27
    assert result["daily_closed"][0]["daily_pnl_cny"] == pytest.approx(27)
    assert result["holdings"] == []


def test_foreign_daily_and_diluted_sale(books, monkeypatch):
    with db.get_conn() as c:
        c.execute("UPDATE positions SET currency='USD'")
        c.execute("UPDATE account_settings SET cost_method='diluted'")
    monkeypatch.setattr(quotes, "refresh_all_prices", lambda **kw: {"T":(10,"USD")})
    trade = ticket("sell",4,11,1,after=37/6,currency="USD")
    trade.diluted=True
    api.book_trade(trade,"local")
    result = api.get_enriched_holdings("local")
    assert result["summary"]["daily_pnl_cny"] == 13*7
    assert result["risk"]["nav"] == result["summary"]["net_assets"]
    assert api.list_closed_trades("local") == []


def test_fx_fails_closed_across_endpoints(books, monkeypatch):
    with db.get_conn() as c:
        db.upsert_cash(c, "B", "USD", 10)
    monkeypatch.setattr(quotes, "get_fx_rates", lambda **kw: {"CNY":1})
    with client_for_books() as client:
        for path in ("/holdings", "/risk"):
            assert client.get(path).status_code == 503


def test_fx_age_and_sanity(tmp_path,monkeypatch):
    path = str(tmp_path/"rates.db")
    db.init_db(path)
    with db.get_conn(path) as c:
        db.upsert_fx(c, "USD", 7)
        db.upsert_fx(c, "JPY", 1)
        db.upsert_fx(c, "HKD", 0.9)
        c.execute("UPDATE fx_rates SET updated_at=datetime('now','localtime','-4 days') WHERE currency='HKD'")
    monkeypatch.setattr(quotes, "fetch_fx_rate", lambda cur: 1 if cur=="USD" else None)
    rates = quotes.get_fx_rates(path)
    assert rates == {"CNY":1, "USD":7} and rates.fallback == ["USD"]


@pytest.mark.parametrize("amount", [100, -100])
def test_rollover_pending_flow_and_ytd(books, monkeypatch, amount):
    s = morning(monkeypatch)
    with db.get_conn() as c:
        db.upsert_snapshot(c, "2026-12-31", 1080,1080,80,1000,0,0,
                           capital=1080,units=1080,unit_nav=1,priced_on="2026-12-30")
        db.add_deposit_record(c,"B",amount,deposit_date="2027-01-01",update_cash=True)
    assert s.take_snapshot()["net_assets"] == 1100
    assert s.take_snapshot() is None
    with db.get_conn() as c:
        snap = c.execute("SELECT * FROM daily_snapshots WHERE date='2027-01-01'").fetchone()
        assert snap["capital"] == snap["units"] == 1080
        assert snap["priced_on"] == "2026-12-31"
        assert snap["unit_nav"] == pytest.approx(1100/1080)
        assert len(db.pending_flows(c,"local")) == 1
        assert db.get_ytd_baselines(c,2027)["T","B"]["price"] == 10
    live = api.get_enriched_holdings("local")["summary"]
    assert live["year_open_date"] == "2026-12-31" and not live["year_gap"]
    assert live["ytd_net_pnl"] == live["ytd_pnl_cny"] == 0
    assert live["unit_nav_est"] == live["unit_nav"]
    monkeypatch.setattr(cal,"now_cn",lambda: datetime(2027,1,2,6,2,tzinfo=cal.CN))
    monkeypatch.setattr(s, "_now_cn", cal.now_cn)
    assert s.take_snapshot()["net_assets"] == 1100 + amount
    with db.get_conn() as c:
        assert not db.pending_flows(c,"local")
        assert c.execute("SELECT unit_nav FROM daily_snapshots ORDER BY date DESC LIMIT 1").fetchone()[0] == pytest.approx(1100/1080)


def test_rollover_unlinked_and_cash_edits(books,monkeypatch):
    s = morning(monkeypatch)
    with db.get_conn() as c:
        db.add_deposit_record(c,"B",100,deposit_date="2027-01-01")
    assert s.take_snapshot() is None
    with db.bind_portfolio(books[1]):
        api.update_cash(api.CashIn(account="B",currency="CNY",balance=1),"local")
        assert s.take_snapshot() is None


def test_retry_only_unfinished(books,monkeypatch):
    s = morning(monkeypatch)
    calls = []
    def fetch(*args, **kwargs):
        calls.append(db.current_path())
        return [None] if len(calls)==1 else [10]
    monkeypatch.setattr(s, "_closing_prices", fetch)
    assert s.run_morning(books, sleep=lambda _:None)
    assert calls == [books[0],books[1],books[0]]
    assert db.DB_PATH == books[0]
    for i, path in enumerate(books):
        with db.get_conn(path) as c:
            assert c.execute("SELECT net_assets FROM daily_snapshots").fetchone()[0] == 1100+i*1000
    assert s.run_morning(books, sleep=lambda _:None)
    assert len(calls)==3


def test_late_and_weekend(books,monkeypatch):
    s = morning(monkeypatch)
    for day,hour in [(1,5),(1,9),(3,6),(4,6)]:
        assert s._capture(datetime(2027,1,day,hour,tzinfo=cal.CN)) is None
    monkeypatch.setattr(s,"_now_cn",lambda: datetime(2027,1,1,9,tzinfo=cal.CN))
    assert s._capture(datetime(2027,1,1,8,59,tzinfo=cal.CN)) is None
    monkeypatch.setattr(cal, "now_cn", lambda:datetime(2027,1,1,5,59,tzinfo=cal.CN))
    assert cal.book_day() == date(2026,12,31)
    assert cal.close_day(date(2026,12,31), "1234.T") == date(2026,12,30)
    assert cal.close_day(date(2027,1,1), "ABC") == date(2026,12,31)
    assert cal.opening_day(2029) == date(2028,12,29)


def test_flex_preview_changed_before_apply(books,monkeypatch):
    source = statement()
    monkeypatch.setattr(flex, "fetch_statement", lambda: source)
    with db.get_conn() as c:
        preview = flex.reconcile(c)
        source["accounts"]["X"]["cash"]["USD"] = 77
        result = flex.apply_diffs(c,[{"kind":"cash","ticker":"USD"}], revision=preview["revision"])
        assert result["skipped"][0]["reason"] == "stale_diff"
        assert not c.execute("SELECT 1 FROM cash_balances WHERE currency='USD'").fetchone()


def test_flex_uses_connection_despite_switch(books, monkeypatch):
    def fetch():
        db.set_active_portfolio(books[1])
        return {"accounts":{**statement()["accounts"],**statement("Y")["accounts"]}}
    monkeypatch.setattr(flex, "fetch_statement", fetch)
    with db.get_conn(books[0]) as c:
        assert flex.reconcile(c)["account"] == "X"


def test_us_dated_close_ignores_extended(books,monkeypatch):
    from zoneinfo import ZoneInfo
    s = morning(monkeypatch)
    def row(day):
        stamp = datetime(2026,12,day,16,tzinfo=ZoneInfo("America/New_York"))
        return {"quote":dict(symbol="ABC",timestamp=stamp.timestamp()*1000,current=10,current_ext=15)}
    monkeypatch.setattr(quotes, "_fetch_xueqiu_raw",lambda symbols:[row(31)])
    assert s._us_closes({"ABC":"ABC"},date(2026,12,31)) == {"ABC":10}
    monkeypatch.setattr(quotes, "_fetch_xueqiu_raw",lambda symbols:[row(30)])
    assert not s._us_closes({"ABC":"ABC"},date(2026,12,31))


def test_flex_batch_atomic_and_reversible(books, monkeypatch):
    with db.get_conn() as c:
        db.upsert_position(c,"Q","Q","美股","盈透","USD",10,9)
        db.upsert_cash(c,"盈透","USD",10)
        source = statement()
        items = [{"kind":"cash","ticker":"USD"}, {"kind":"missing_ibkr","ticker":"Q"}]
        monkeypatch.setattr(flex, "fetch_statement", lambda: source)
        result = flex.apply_diffs(c, items)
        assert not result["applied"]
        assert c.execute("SELECT balance FROM cash_balances WHERE currency='USD'").fetchone()[0] == 10
        source["accounts"]["X"]["trades"] = [dict(ticker="Q", quantity=-10, price=11, fee=2,
                                                   currency="USD", date="2026-12-29")]
        result = flex.apply_diffs(c, items)
        assert len(result["applied"]) == 2
        assert c.execute("SELECT realized_pnl_cny FROM closed_trades").fetchone()[0] == 126
        assert c.execute("SELECT balance FROM cash_balances WHERE currency='USD'").fetchone()[0] == 55
        assert not flex.apply_diffs(c,items)["applied"]


def test_flex_wrong_child_account(books):
    import pytest
    with pytest.raises(ValueError):
        flex._parse('<FlexStatements><FlexStatement accountId="X" toDate="20261229">'
                    '<CashReportCurrency accountId="Y" currency="USD" endingCash="3"/>'
                    '</FlexStatement></FlexStatements>')


def test_delayed_quote_is_labeled(books,monkeypatch):
    monkeypatch.setattr(quotes,"get_price_as_of",lambda t:"2026-12-21")
    data = api.get_enriched_holdings("local")
    assert data["summary"]["stale_price_count"] == data["risk"]["stale_price_count"] == 1
    assert data["summary"]["unit_nav_est"] is None
    assert data["summary"]["daily_pnl_cny"] is None


@pytest.mark.parametrize("hour,minute,expected", [(16,59,70), (17,0,None), (17,30,None)])
def test_prior_us_session_not_replayed_in_new_book_day(books,monkeypatch,hour,minute,expected):
    from zoneinfo import ZoneInfo
    stamp = datetime(2026,12,31,hour,minute,tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr(cal, "now_cn", lambda: stamp.astimezone(cal.CN))
    monkeypatch.setattr(quotes, "_ny_now",lambda: stamp)
    with db.get_conn() as c:
        c.execute("UPDATE positions SET market='美股',currency='USD'")
    monkeypatch.setattr(quotes,"refresh_all_prices",lambda **kw: {"T":(10,"USD")})
    assert api.get_enriched_holdings("local")["summary"]["daily_pnl_cny"] == expected


def test_duplicate_does_not_backfill_any_historical_field(books):
    with db.get_conn() as c:
        db.upsert_snapshot(c,"2026-12-15",10,10,10,0,0,0)
        assert not db.upsert_snapshot(c,"2026-12-15",20,20,20,0,0,0,realized_pnl_cny=999)
    db.init_db()
    with db.get_conn() as c:
        assert tuple(c.execute("SELECT net_assets,realized_pnl_cny FROM daily_snapshots").fetchone()) == (10,None)


def test_morning_job_dated_both_markets_and_repeated_broker(books, monkeypatch):
    from backend.services import portfolio_snapshot as s
    from zoneinfo import ZoneInfo
    stamp = datetime(2026,12,31,16,0,tzinfo=ZoneInfo("America/New_York"))
    now = datetime(2027,1,1,6,2,tzinfo=cal.CN)
    monkeypatch.setattr(cal, "now_cn", lambda: now)
    monkeypatch.setattr(s, "_now_cn", lambda: now)
    monkeypatch.setattr(s, "fetch_fx_rate", lambda cur: {"USD":7}.get(cur))
    monkeypatch.setattr(quotes, "_fetch_xueqiu_raw", lambda _: [
        {"quote":{"symbol":"ABC","timestamp":stamp.timestamp()*1000,"current":10,"currency":"USD"}}])
    monkeypatch.setattr(quotes, "prime_price_cache", lambda _: None)
    monkeypatch.setattr(quotes, "get_price_as_of", lambda _: "2026-12-31")
    domestic = Mock(return_value=(12, "CNY"))
    monkeypatch.setattr(s, "fetch_price", domestic)
    with db.get_conn() as c:
        c.execute("UPDATE positions SET ticker='600000.SS'")
        c.execute("UPDATE ytd_baseline_prices SET ticker='600000.SS'")
        for broker in ["B","C"]:
            c.execute("INSERT INTO positions(ticker,name,market,broker,currency,quantity,cost_price,status,"
                      "created_at,updated_at,user_id) VALUES('ABC','Test','美股',?,'USD',1,8,'open',"
                      "'2026-12-31','2026-12-31','local')", (broker,))
    assert s.take_snapshot()["net_assets"] == 1260
    domestic.assert_called_once_with("600000.SS", regular_only=True)
    with db.get_conn() as c:
        assert len(db.get_ytd_baselines(c,2027)) == 3


def test_cloud_jobs_are_bound_to_each_book(books, monkeypatch):
    from backend.services import snapshot_scheduler as scheduler, portfolio_snapshot as s
    visits = []
    monkeypatch.setattr(s, "take_snapshot", lambda **kw: visits.append(db.current_path()))
    scheduler._snapshot_all_users()
    assert visits == books and db.current_path() == books[0]


def test_undated_quotes_visible_on_all_views(books, monkeypatch):
    monkeypatch.setattr(quotes,"get_price_as_of",lambda _: None)
    data = api.get_enriched_holdings("local")
    assert data["risk"]["undated_price_count"] == data["summary"]["undated_price_count"] == 1


def test_rollover_cost_only_edit_is_detected(books, monkeypatch):
    s = morning(monkeypatch)
    api.upsert_position_api(api.PositionIn(ticker="T", name="Test", market="A股", broker="B",
                                         currency="CNY", quantity=10, cost_price=7), "local")
    with db.get_conn() as c:
        # Simulate a legacy timestamp with no reliable time zone.
        c.execute("UPDATE positions SET updated_at='2026-12-30' WHERE ticker='T'")
    assert s.take_snapshot() is None


def test_dated_creation_at_end_of_december(books, monkeypatch):
    s = morning(monkeypatch)
    with db.get_conn() as c:
        c.execute("UPDATE positions SET created_at='2026-12-31 10:00:00'")
    assert s.take_snapshot()["net_assets"] == 1100
