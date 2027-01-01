import datetime

from backend.services import portfolio_prices as prices


def test_fund_nav_pair_keeps_yesterdays_nav_as_daily_base(monkeypatch):
    class FakeDate(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 8, 6)  # Thursday

    monkeypatch.setattr("backend.services.portfolio_calendar.book_day", FakeDate.today)
    monkeypatch.setattr("backend.persistent_cache.put", lambda *a, **k: None)
    nav, currency, previous = prices._fund_nav_pair([
        {"FSRQ": "2026-08-05", "DWJZ": "4.0520"},
        {"FSRQ": "2026-08-04", "DWJZ": "3.9710"},
    ], "001071", "test")

    assert (nav, currency, previous) == (4.052, "CNY", 3.971)
    assert prices._fund_nav_meta["001071"]["nav_date"] == "2026-08-05"


def test_fund_nav_pair_zeroes_genuinely_stale_feed(monkeypatch):
    class FakeDate(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 8, 6)

    monkeypatch.setattr("backend.services.portfolio_calendar.book_day", FakeDate.today)
    monkeypatch.setattr("backend.persistent_cache.put", lambda *a, **k: None)
    nav, _, previous = prices._fund_nav_pair([
        {"FSRQ": "2026-08-03", "DWJZ": "3.7970"},
        {"FSRQ": "2026-07-31", "DWJZ": "3.9200"},
    ], "001071", "test")

    assert nav == previous == 3.797


def test_cached_fund_move_expires_at_beijing_roll_not_midnight(monkeypatch):
    import time
    from backend.services import portfolio_calendar as cal, portfolio_marks as marks
    code = "000001"
    entry = (4.2, "CNY", 4.0, time.time(), "eastmoney_mobile", "2026-12-31", False)
    monkeypatch.setattr(prices, "_price_cache", {code:entry})
    for stamp, base in [("2027-01-01 05:59", 4.0), ("2027-01-01 06:00", 4.2),
                        ("2027-01-04 11:00", 4.2)]:
        now = datetime.datetime.fromisoformat(stamp).replace(tzinfo=cal.CN)
        monkeypatch.setattr(cal, "now_cn", lambda: now)
        assert marks.reference(code, "基金", cal.book_day()) == base
        assert prices.get_previous_close(code) == base
    assert prices._price_cache[code] == entry
