"""Yearly records are read-only projections of a single ledger."""
from datetime import date
from contextlib import closing

import pytest
from backend.services import portfolio_db as db
from backend.services.portfolio_annual import annual_records


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = str(tmp_path / "annual.db")
    monkeypatch.setattr(db, "PORTFOLIOS", [])
    db.init_db(path)
    with closing(db.get_conn(path)) as c:
        yield c


def close(c, capture, pricing, assets, unit, user="local"):
    db.upsert_snapshot(c, capture, assets, assets, assets, 0, 0, 0, capital=100,
                       units=assets/unit if unit else None, unit_nav=unit, priced_on=pricing, user_id=user)


def flow(c, amount, day, posted):
    c.execute("INSERT INTO deposit_history (broker,amount_cny,deposit_date,unitized_on,user_id) "
              "VALUES ('B',?,?,?,'local')", (amount,day,posted))


def test_legacy_year_and_new_opening(ledger):
    close(ledger, "2026-03-07", None, 100, None)
    close(ledger, "2026-07-04", "2026-07-03", 120, 1.2)
    close(ledger, "2027-01-01", "2026-12-31", 195, 1.3)
    close(ledger, "2027-01-01", "2026-12-31", 800, 8, "second")
    flow(ledger, 60, "2026-10-01", "2026-10-02")
    flow(ledger, 25, "2027-01-01", None)
    changes = ledger.total_changes
    current, old = annual_records(ledger, "local", date(2027, 1, 1), 220, 1.3)
    assert old["start"] == "2026-03-06" and old["dietz_start"] == "2026-07-03"
    assert old["end"] == current["start"] == current["dietz_start"] == "2026-12-31"
    assert old["closing_nav"] == current["opening_nav"] == 1.3
    assert old["net_pnl"] == 15 and old["twr"] == pytest.approx(30)
    assert old["dietz"] == round(1500 / (120 + 60 * 91 / 181), 2)
    assert current["net_pnl"] == current["dietz"] == current["twr"] == 0
    assert current["net_assets"] == 220
    assert ledger.total_changes == changes
    assert annual_records(ledger, "local", date(2027, 1, 2), 242, 1.43)[1] == old


def test_unavailable_live_prices_do_not_hide_completed_year(ledger):
    close(ledger, "2026-07-04", "2026-07-03", 100, 1)
    close(ledger, "2027-01-01", "2026-12-31", 110, 1.1)
    now, old = annual_records(ledger, "local", date(2027, 1, 1), None, None)
    assert now["twr"] is now["net_pnl"] is now["dietz"] is None
    assert old["dietz"] == old["net_pnl"] == 10


def test_gap_cannot_be_bridged_by_later_snapshot(ledger):
    close(ledger, "2026-12-31", "2026-12-30", 100, 1)
    close(ledger, "2027-01-05", "2027-01-04", 200, 2)
    now, old = annual_records(ledger, "local", date(2027, 1, 5), 210, 2.1)
    assert old["status"] == "missing_close" and now["status"] == "missing_open"
    for row in (now,old):
        assert row["twr"] is row["net_pnl"] is row["dietz"] is None


def test_late_entries_follow_unitization_and_weekend_year_end(ledger):
    close(ledger, "2027-01-01", "2026-12-31", 100, 1)
    close(ledger, "2028-01-01", "2027-12-31", 120, 1.2)
    close(ledger, "2028-12-30", "2028-12-29", 165, 1.32)
    flow(ledger, 30, "2027-11-01", "2028-01-04")
    current, previous, older = annual_records(ledger,"local",date(2029,1,1),165,1.32)
    assert previous["start"] == "2027-12-31"
    assert current["start"] == previous["end"] == "2028-12-29"
    assert older["net_pnl"] == 20 and previous["net_pnl"] == 15
    assert previous["dietz"] == 10 and current["net_pnl"] == 0


def opening_book(c):
    from backend.services import portfolio_daily
    close(c, "2027-01-01", "2026-12-31", 700, 1.4)
    db.upsert_position(c, "ABC", "Example", "美股", "B", "USD", 10, 8)
    c.execute("UPDATE positions SET created_at='2026-10-01',updated_at='2026-12-01'")
    c.execute("DELETE FROM ytd_baseline_prices")
    db.record_ytd_baselines(c, 2027, {("ABC","B"): (10, "USD", 10, 8)}, "2026-12-31")
    # Prior-year statement posted after the close. Current cash remains visible.
    db.upsert_cash(c, "B", "USD", 1)
    db.compute_capital(c, {"USD":7, "CNY":1})
    portfolio_daily.record(c,"local","B","","","USD",0,None,day="2026-12-31")


def overview(c, day, monkeypatch):
    from backend.services import portfolio_holdings, portfolio_prices, portfolio_daily
    monkeypatch.setattr(portfolio_prices, "_price_cache", {})
    ps = [dict(row) for row in c.execute("SELECT * FROM positions")]
    return portfolio_holdings.build_holdings(
        c, "local", day, ps, portfolio_daily.executions(c,"local",day.isoformat()),
        {"ABC": (10.2, "USD")}, {"USD": 7.1, "CNY": 1}, {}, {})


@pytest.mark.parametrize("day", [date(2027,1,1), date(2027,1,2), date(2027,1,3)])
def test_closed_opening_uses_verified_prices_and_official_nav(ledger, day, monkeypatch):
    opening_book(ledger)
    count = ledger.total_changes
    result = overview(ledger, day, monkeypatch)
    s, h = result["summary"], result["holdings"][0]
    assert s["ytd_net_pnl"] == s["ytd_mwr"] == s["annual_records"][0]["twr"] == 0
    assert s["annual_records"][0]["net_assets"] == 700
    assert s["unit_nav_est"] == s["unit_nav"] == 1.4
    assert s["annual_records"][0]["opening_only"] and s["cash_cny"] == 7.1
    assert h["price"] == 10 and h["price_date"] == "2026-12-31"
    assert h["daily_pnl_cny"] == h["daily_pnl_pct"] == s["daily_pnl_cny"] == 0
    assert s["daily_missing"] == s["ytd_pnl_cny"] == 0
    assert ledger.total_changes == count


@pytest.mark.parametrize("change", ["opened", "flow", "trade", "missing_base", "wrong_currency", "other_quantity"])
def test_never_invent_an_opening_or_hide_new_activity(ledger, monkeypatch, change):
    from backend.services import portfolio_daily
    opening_book(ledger)
    day = date(2027,1,4 if change == "opened" else 1)
    if change == "flow":
        flow(ledger, 10, "2027-01-01", None)
    if change == "trade":
        portfolio_daily.record(ledger,"local","B","ABC","美股","USD",1,None,day="2027-01-01")
    if change == "missing_base":
        ledger.execute("DELETE FROM ytd_baseline_prices")
    if change == "wrong_currency":
        ledger.execute("UPDATE ytd_baseline_prices SET currency='HKD'")
    if change == "other_quantity":
        ledger.execute("UPDATE positions SET quantity=12")
    s = overview(ledger, day, monkeypatch)["summary"]
    assert not s["annual_records"][0].get("opening_only")
    assert s["daily_missing"] == 1 and s["daily_pnl_cny"] is None
    assert s["unit_nav_est"] != 1.4


def test_closed_new_year_morning_still_backs_up(ledger, monkeypatch):
    from backend.services import portfolio_snapshot as snap, portfolio_calendar as cal
    from datetime import datetime
    opening_book(ledger)
    path = ledger.execute("PRAGMA database_list").fetchone()[2]
    ledger.commit()
    monkeypatch.setattr(snap, "_now_cn", lambda: datetime(2027,1,2,6,2,tzinfo=cal.CN))
    backup = []
    monkeypatch.setattr(snap, "backup_db", lambda paths: backup.append(paths) or True)
    monkeypatch.setattr(snap, "fetch_fx_rate", lambda cur: None)
    monkeypatch.setattr(snap, "_wait_for_retry", lambda delay: None)
    assert snap.run_scheduled([path]) == 0
    assert backup == [(path,)]
    assert ledger.execute("SELECT count(*) FROM daily_snapshots").fetchone()[0] == 1
