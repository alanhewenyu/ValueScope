"""Offline year-end rehearsal. No external prices, credentials or user data."""
from datetime import datetime, timedelta
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from backend.routers import portfolio as api
from backend.services import portfolio_calendar as cal, portfolio_db as db
from backend.services import portfolio_prices as prices, portfolio_snapshot as snap
from backend.services import ibkr_flex, snapshot_scheduler


@pytest.fixture
def account(monkeypatch, tmp_path):
    monkeypatch.setattr(db, 'DB_PATH', str(tmp_path / 'isolated.db'))
    monkeypatch.setattr(db, 'PORTFOLIOS', [])
    db.init_db()
    state = {'price': 110, 'stamp': '2026-12-31 06:10'}
    def clock():
        return datetime.fromisoformat(state['stamp']).replace(tzinfo=cal.CN)
    monkeypatch.setattr(cal, 'now_cn', clock)
    monkeypatch.setattr(snap, '_now_cn', clock)
    monkeypatch.setattr(snap, 'fetch_fx_rate', lambda cur: 1)
    monkeypatch.setattr(snap, 'fetch_price', lambda tk, regular_only: (state['price'], 'CNY'))
    monkeypatch.setattr(prices, 'fetch_price', lambda tk: (state['price'], 'CNY'))
    monkeypatch.setattr(prices, 'is_price_stale', lambda tk: False)
    # Mock the dated close and batch quote interfaces, keeping this rehearsal offline.
    monkeypatch.setattr(prices, 'get_price_as_of', lambda tk:
                        cal.close_day(clock().date() - timedelta(days=1), tk).isoformat())
    monkeypatch.setattr(prices, 'get_fx_rates', lambda **kw: {'CNY': 1})
    monkeypatch.setattr(prices, 'prime_price_cache', lambda ts: None)
    monkeypatch.setattr(prices, 'refresh_all_prices', lambda **kw:
                        {tk: (state['price'], 'CNY') for tk in kw['tickers']})
    monkeypatch.setattr(db, 'get_dcf_valuations', lambda: {})
    with db.get_conn() as c:
        db.upsert_account_setting(c, 'IB', 'cost', cost_method='average')
        db.upsert_position(c, 'ABC', 'Example', 'A股', 'IB', 'CNY', 10, 80)
        c.execute("INSERT INTO industry_cache(ticker, sector) VALUES ('ABC', 'Example')")
        c.execute("UPDATE positions SET created_at='2026-12-30', updated_at='2026-12-30'")
        c.execute("UPDATE ytd_baseline_prices SET date='2026-12-30'")
    snap.take_snapshot()
    state.update(stamp='2027-01-01 06:10', price=120)
    yield state
    c.close()


def trade(**kwargs):
    args = dict(ticker='ABC', name='Example', market='A股', broker='IB', currency='CNY',
                side='sell', quantity=4, price=130, cost_price=80, expected_qty=10,
                expected_cost=80, fx=1, cash_currency='CNY')
    return api.book_trade(api.TradeIn(**(args | kwargs)), 'local')


def summary():
    return api.get_enriched_holdings('local')['summary']


def test_midnight_read_does_not_lock_quote(account):
    account.update(stamp='2027-01-01 05:59', price=123)
    assert summary()['report_year'] == 2026
    assert not snap.take_snapshot()
    account['stamp'] = '2027-01-01 06:04'
    assert summary()['year_gap'] and summary()['ytd_pnl_cny'] is None
    with db.get_conn() as c:
        assert not db.get_ytd_baselines(c, 2027)
    account.update(stamp='2027-01-01 06:10', price=120)
    assert snapshot_scheduler._closing_morning(cal.now_cn())
    snap.take_snapshot()
    assert summary()['year_open_date'] == '2026-12-31'
    assert summary()['ytd_net_pnl'] == summary()['ytd_pnl_cny'] == 0
    with db.get_conn() as c:
        assert db.get_ytd_baselines(c, 2026)['ABC', 'IB']['price'] == 80
        assert db.get_ytd_baselines(c, 2027)['ABC', 'IB']['price'] == 120
        assert not db.get_ytd_baselines(c, 2027, 'other')
    account.update(stamp='2027-01-05 06:10', price=132)
    snap.take_snapshot()
    s = summary()
    assert s['unit_nav'] == pytest.approx(1.65)
    assert s['ytd_net_pnl'] == s['ytd_pnl_cny'] == 120
    assert s['ytd_mwr'] == 10
    assert api.get_enriched_holdings('local')['holdings'][0]['ytd_pnl_pct'] == 10
    assert api.list_snapshots(90, 'local')[1]['priced_on'] == '2026-12-31'


@pytest.mark.parametrize('amount', [300, -300])
@pytest.mark.parametrize('early', [True, False])
def test_flows_and_duplicate_job(account, amount, early):
    if not early:
        snap.take_snapshot()
    with db.get_conn() as c:
        db.add_deposit_record(c, 'IB', amount, deposit_date='2027-01-01', update_cash=True)
    snap.take_snapshot()
    assert not snap.take_snapshot(force=True)
    with db.get_conn() as c:
        assert len(db.pending_flows(c, 'local')) == 1
        assert c.execute("SELECT net_assets FROM daily_snapshots WHERE date='2027-01-01'").fetchone()[0] == 1200
    assert summary()['unit_nav_est'] == 1.5
    assert summary()['ytd_net_pnl'] == 0
    account.update(stamp='2027-01-02 06:10')
    snap.take_snapshot()
    assert summary()['unit_nav'] == 1.5
    assert summary()['ytd_mwr'] == 0
    with db.get_conn() as c:
        assert not db.pending_flows(c, 'local')
        assert db.compute_capital(c, {'CNY': 1}) == 800 + amount


def test_missing_price_recovery(account):
    account['price'] = None
    assert snap.take_snapshot() is None
    account['price'] = 120
    assert snap.take_snapshot()
    assert summary()['ytd_net_pnl'] == 0


def test_no_substitution_on_missed_close(account):
    account.update(stamp='2027-01-05 06:10', price=135)
    snap.take_snapshot()
    s = summary()
    assert s['year_gap'] and s['ytd_missing'] == 1
    assert s['ytd_net_pnl'] is s['ytd_mwr'] is s['ytd_pnl_cny'] is None


def test_sell_then_buy_then_full_exit(account):
    snap.take_snapshot()
    account.update(stamp='2027-01-04 15:00', price=140)
    trade()
    assert summary()['ytd_pnl_cny'] == 160  # 4*10 + 6*20
    trade(side='buy', expected_qty=6, price=130, cost_price=100)
    assert summary()['ytd_pnl_cny'] == 200  # +4*10, no double subtraction
    trade(quantity=10, expected_cost=100, price=140)
    s = summary()
    assert s['cash_cny'] == 1400 and s['has_records']
    assert s['ytd_net_pnl'] == s['ytd_pnl_cny'] == 200
    trade(side='buy', quantity=5, expected_qty=0, expected_cost=0, price=135, cost_price=135)
    assert summary()['ytd_pnl_cny'] == 225
    assert api.get_enriched_holdings("local")["ytd_realized_by_ticker"] == {"ABC":200}


def test_average_add_before_partial_sale(account):
    snap.take_snapshot()
    account.update(stamp='2027-01-04 15:00', price=140)
    trade(side='buy', quantity=10, price=100, cost_price=90)
    trade(expected_qty=20, expected_cost=90, quantity=10)
    assert summary()['ytd_pnl_cny'] == summary()['ytd_net_pnl'] == 500


def test_trade_replay_and_oversell_rejected(account):
    snap.take_snapshot()
    with pytest.raises(HTTPException) as e:
        trade(quantity=11)
    assert e.value.status_code == 422
    trade()
    with pytest.raises(HTTPException) as e:
        trade()
    assert e.value.status_code == 409
    assert summary()['cash_cny'] == 520


def test_trade_rolls_back_if_credit_fails(account, monkeypatch):
    snap.take_snapshot()
    def fail(*a, **kw):
        raise sqlite3.OperationalError('simulated disk error')
    monkeypatch.setattr(db, 'upsert_cash', fail)
    with pytest.raises(sqlite3.OperationalError):
        trade()
    with db.get_conn() as c:
        assert c.execute('SELECT quantity FROM positions').fetchone()[0] == 10
        assert c.execute('SELECT count(*) FROM closed_trades').fetchone()[0] == 0
        assert db.get_ytd_baselines(c, 2027)['ABC', 'IB']['remaining_gain'] is None


def test_previous_year_flex_sale(account):
    snap.take_snapshot()
    with db.get_conn() as c:
        pos = c.execute('SELECT * FROM positions').fetchone()
        ibkr_flex._book_sell(c, pos, [{'date':'2026-12-31','quantity':-1,'price':125}], 1, 'local', rate=1)
        assert c.execute('SELECT ytd_pnl_cny_locked FROM closed_trades').fetchone()[0] == 45
    assert summary()['ytd_pnl_cny'] == 0


def test_auth_and_flow_dates(account, monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    monkeypatch.setenv('RAILWAY_ENVIRONMENT', 'production')
    assert client.get('/holdings').status_code == 401
    assert client.get('/import-template/portfolio').status_code == 200
    app.dependency_overrides[api.get_current_user] = lambda: 'other'
    assert client.get('/holdings').json()['holdings'] == []
    assert client.get('/ibkr-recon').status_code == 403
    for day in ('', '2026-02-29', '2027-01-02'):
        res = client.post('/deposit-history', json={'broker':'B','amount_cny':20,'deposit_date':day})
        assert res.status_code == 422


def test_same_day_and_backdated_capital(account):
    with db.get_conn() as c:
        for day in ['2026-12-31','2026-12-11']:
            db.add_deposit_record(c,'IB',100,deposit_date=day,update_cash=True)
        assert db.compute_capital(c, {'CNY':1}) == 1000


def test_realized_isolation(account):
    with db.get_conn() as c:
        db.insert_closed_trade(c, 'AAA','A','A股','X','CNY',800,
                               close_date='2026-12-31', realized_pnl_cny=800,user_id='other')
    snap.take_snapshot()
    db.init_db()
    with db.get_conn() as c:
        assert c.execute("SELECT realized_pnl_cny FROM daily_snapshots WHERE date='2027-01-01'").fetchone()[0] == 0


def test_dietz_weighted_flow(account):
    snap.take_snapshot()
    with db.get_conn() as c:
        db.add_deposit_record(c,'IB',200,deposit_date='2027-01-02',update_cash=True)
    account.update(stamp='2027-01-04 14:00',price=133)
    s = summary()
    assert s['ytd_mwr'] == 10  # 130 / (1200 + 200*2/4)
    assert s['ytd_net_pnl'] == 130


def test_fx_fallback_cannot_freeze_missing_rate(account, monkeypatch):
    with db.get_conn() as c:
        db.upsert_cash(c, 'IB', 'USD', 100)
    monkeypatch.setattr(snap, 'fetch_fx_rate', lambda cur: None if cur=='USD' else 1)
    assert not snap.take_snapshot()
    with db.get_conn() as c:
        assert not db.get_ytd_baselines(c,2027)


def test_cash_only_and_negative_balances(account):
    with db.get_conn() as c:
        c.execute("DELETE FROM positions")
        db.upsert_cash(c,'IB','CNY',1250)
        db.upsert_cash(c,'OTHER','CNY',-50)
    snap.take_snapshot()
    assert summary()['net_assets'] == 1200
    assert summary()['leverage_cny'] == 50
    assert summary()['ytd_net_pnl'] == 0


def test_merge_preserves_baseline_and_conflict_aborts(account):
    snap.take_snapshot()
    api.merge_accounts(api.MergeAccountRequest(source='IB',target='New'), 'local')
    with db.get_conn() as c:
        assert db.get_ytd_baselines(c,2027)['ABC','New']['price']==120
        db.upsert_position(c,'ABC','Example','A股','Orig','CNY',2,111)
        db.upsert_cash(c,'Orig','CNY',900)
    with pytest.raises(HTTPException) as e:
        api.merge_accounts(api.MergeAccountRequest(source='Orig',target='New'),'local')
    assert e.value.status_code == 409
    with db.get_conn() as c:
        assert c.execute("SELECT balance FROM cash_balances WHERE account='Orig'").fetchone()[0] == 900


def test_diluted_partial_then_exit(account):
    with db.get_conn() as c:
        db.upsert_account_setting(c,'IB','cost',cost_method='diluted')
    snap.take_snapshot()
    account.update(stamp='2027-01-04 14:00', price=140)
    trade(diluted=True,cost_price=280/6)
    assert summary()['ytd_pnl_cny'] == 160
    trade(expected_qty=6, quantity=6, price=140, expected_cost=280/6)
    assert summary()['ytd_pnl_cny'] == summary()['ytd_net_pnl'] == 160


def test_book_day_and_weekend():
    assert cal.opening_day(2027).isoformat()=='2026-12-31'
    assert cal.opening_day(2029).isoformat()=='2028-12-29'
    assert snapshot_scheduler._closing_morning(datetime(2028,12,30,6,10,tzinfo=cal.CN))


def test_same_symbol_and_broker_two_accounts(account):
    account['stamp'] = '2026-12-31 14:00'
    with db.get_conn() as c:
        db.upsert_position(c,'ABC','Example','A股','IB','CNY',3,90,user_id='second')
        c.execute("UPDATE positions SET updated_at='2026-12-31' WHERE user_id='second'")
    account['stamp'] = '2027-01-01 06:10'
    db.init_db()
    snap.take_snapshot()
    account['price'] = 132
    snap.take_snapshot(user_id='second')
    db.init_db()
    with db.get_conn() as c:
        assert db.get_ytd_baselines(c,2027)['ABC','IB']['price']==120
        assert db.get_ytd_baselines(c,2027,'second')['ABC','IB']['price']==132


def test_move_broker_preserves_annual_baseline(account):
    snap.take_snapshot()
    api.upsert_position_api(api.PositionIn(ticker='ABC',name='Example',market='A股',
        broker='NEW',previous_broker='IB',currency='CNY',quantity=10,cost_price=80),'local')
    assert summary()['ytd_pnl_cny']==0
    with db.get_conn() as c:
        assert db.get_ytd_baselines(c,2027)['ABC','NEW']['price']==120
        assert db.get_ytd_baselines(c,2026)['ABC','IB']['price']==80


def test_margin_owners_survive_restart(account):
    with db.get_conn() as c:
        db.upsert_margin(c, 'IB', 'in', 'USD', 130)
        db.upsert_margin(c, 'IB', 'in', 'USD', 275, user_id='second')
    db.init_db()
    db.init_db()
    with db.get_conn() as c:
        assert dict(c.execute('SELECT user_id, amount FROM margin_balances')) == {
            'local': 130, 'second': 275}


def test_new_year_first_buy_cannot_rewrite_old_year(account):
    with db.get_conn() as c:
        db.upsert_position(c, 'ABC', 'Example', 'A股', 'IB', 'CNY', 3, 90, user_id='second')
    assert not snap.take_snapshot(user_id='second')
    with db.get_conn() as c:
        assert db.get_ytd_baselines(c, 2027, 'second')['ABC', 'IB']['price'] == 90
        assert not c.execute("SELECT 1 FROM daily_snapshots WHERE user_id='second'").fetchone()
