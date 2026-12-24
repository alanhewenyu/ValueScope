import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.services import portfolio_prices as prices

NY = ZoneInfo("America/New_York")


def _ms(y, m, d, hh, mm=0):
    """Epoch milliseconds for a New York wall-clock time."""
    return int(datetime.datetime(y, m, d, hh, mm, tzinfo=NY).timestamp() * 1000)


def _quote(**over):
    """A Monday quote: Friday close 312.41, Monday regular close 313.33."""
    q = {
        "symbol": "AAPL",
        "last_close": 312.41,
        "current": 313.33,
        "timestamp": _ms(2026, 8, 10, 16, 0),
        "current_ext": None,
        "timestamp_ext": None,
        "current_night_session": None,
        "timestamp_night_session": None,
    }
    q.update(over)
    return q


@pytest.mark.parametrize("ticker,expected", [
    ("AAPL", "AAPL"),
    ("brk-b", "BRK.B"),
    ("0700.HK", None),
    ("600415.SS", None),
    ("7203.T", None),
    ("001071", None),
])
def test_us_symbol_only_matches_us_tickers(ticker, expected):
    assert prices._xueqiu_us_symbol(ticker) == expected


def test_regular_session_measures_from_previous_close():
    now = datetime.datetime(2026, 8, 10, 11, 0, tzinfo=NY)
    q = _quote(current=315.0, timestamp=_ms(2026, 8, 10, 11, 0))
    assert prices._xueqiu_pick_quote(q, now) == (315.0, 312.41, "regular")


def test_after_hours_keeps_the_previous_close_as_the_days_base():
    # 18:00 NY: the regular session's move is still part of today, so the
    # reference must stay Friday's close (not today's 16:00 close).
    now = datetime.datetime(2026, 8, 10, 18, 0, tzinfo=NY)
    q = _quote(current_ext=310.0, timestamp_ext=_ms(2026, 8, 10, 18, 0))
    assert prices._xueqiu_pick_quote(q, now) == (310.0, 312.41, "extended")


def test_overnight_session_rolls_the_day_at_2000_ny():
    # 22:00 NY Monday: past the roll, so the base is Monday's regular close.
    now = datetime.datetime(2026, 8, 10, 22, 0, tzinfo=NY)
    q = _quote(current_night_session=316.0, timestamp_night_session=_ms(2026, 8, 10, 22, 0))
    assert prices._xueqiu_pick_quote(q, now) == (316.0, 313.33, "night")


def test_overnight_session_after_midnight_still_bases_on_yesterdays_close():
    # 03:00 NY Tuesday — the live overnight print, the window where Yahoo has
    # nothing and the tracker used to sit frozen on the 20:00 price.
    now = datetime.datetime(2026, 8, 11, 3, 0, tzinfo=NY)
    q = _quote(
        current_ext=313.25, timestamp_ext=_ms(2026, 8, 10, 19, 59),
        current_night_session=313.0, timestamp_night_session=_ms(2026, 8, 11, 3, 0),
    )
    assert prices._xueqiu_pick_quote(q, now) == (313.0, 313.33, "night")


def test_pre_market_measures_from_yesterdays_close():
    now = datetime.datetime(2026, 8, 11, 7, 0, tzinfo=NY)
    q = _quote(current_ext=318.0, timestamp_ext=_ms(2026, 8, 11, 7, 0))
    assert prices._xueqiu_pick_quote(q, now) == (318.0, 313.33, "extended")


def test_no_session_today_zeroes_the_daily_move():
    # Saturday: newest print is Friday's after-hours, and pairing it with any
    # earlier close would replay Friday's move as today's.
    now = datetime.datetime(2026, 8, 15, 10, 0, tzinfo=NY)
    q = _quote(
        current=313.33, timestamp=_ms(2026, 8, 14, 16, 0),
        current_ext=313.25, timestamp_ext=_ms(2026, 8, 14, 19, 59),
    )
    price, prev, session = prices._xueqiu_pick_quote(q, now)
    assert (price, prev) == (313.25, 313.25)


def test_absurd_overnight_print_falls_back_to_the_regular_close():
    now = datetime.datetime(2026, 8, 10, 22, 0, tzinfo=NY)
    q = _quote(current_night_session=31.33, timestamp_night_session=_ms(2026, 8, 10, 22, 0))
    # The fallback still values the position, but has no new-session reference.
    assert prices._xueqiu_pick_quote(q, now) == (313.33, None, "regular")


def test_batch_maps_symbols_back_to_tickers(monkeypatch):
    captured = {}

    def fake_raw(symbols):
        captured["symbols"] = symbols
        return [
            {"quote": _quote(symbol="AAPL", current_night_session=316.0,
                             timestamp_night_session=_ms(2026, 8, 10, 22, 0))},
            {"quote": _quote(symbol="BRK.B", current=520.0, last_close=515.0)},
        ]

    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", fake_raw)
    # The quotes above are stamped 2026-08-10, so the session has to be judged
    # against that evening — on the real clock every print is a past session's
    # and the daily move is correctly zeroed, which is a different test.
    now = datetime.datetime(2026, 8, 10, 22, 30, tzinfo=NY)
    out = prices._fetch_xueqiu_us_batch(["AAPL", "BRK-B", "0700.HK"], now=now)

    assert "0700.HK" not in captured["symbols"]
    assert set(out) == {"AAPL", "BRK-B"}
    assert out["BRK-B"] == (520.0, "USD", None)
    assert out["AAPL"] == (316.0, "USD", 313.33)
    assert prices.get_price_session  # session tags recorded per ticker
    assert prices._us_session_tag["BRK-B"] == "regular"


def test_batch_regular_only_ignores_the_extended_book(monkeypatch):
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", lambda symbols: [
        {"quote": _quote(current_night_session=316.0,
                         timestamp_night_session=_ms(2026, 8, 10, 22, 0))},
    ])
    out = prices._fetch_xueqiu_us_batch(["AAPL"], regular_only=True)
    assert out["AAPL"] == (313.33, "USD", 312.41)


def test_batch_survives_a_dead_feed(monkeypatch):
    def boom(symbols):
        raise RuntimeError("400016")

    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", boom)
    assert prices._fetch_xueqiu_us_batch(["AAPL"]) == {}


def _tx_row(symbol, price="313.33", stamp="2026-08-10 16:00:01", currency="USD"):
    fields = [""] * 37
    fields[0], fields[2] = f'v_us{symbol}="200', symbol + ".OQ"
    fields[3], fields[4], fields[30], fields[35] = price, "312.41", stamp, currency
    return "~".join(fields) + '";'


@pytest.fixture
def outage(monkeypatch):
    calls = []
    monkeypatch.setattr(prices, "_price_cache", {})
    monkeypatch.setattr(prices, "FMP_API_KEY", "")
    monkeypatch.setattr(prices, "_ny_now", lambda: datetime.datetime(2026, 8, 10, 23, tzinfo=NY))

    def rejected(symbols):
        calls.append(symbols)
        raise RuntimeError("400016")

    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: "", raising=False)
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda _: [], raising=False)
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", rejected)
    monkeypatch.setattr(prices, "_fetch_yfinance", lambda *a: (None, "USD", None))
    monkeypatch.setattr(prices, "_fetch_tencent_raw", lambda symbols: "\n".join(
        _tx_row(s[2:]) for s in symbols.split(",")))
    return calls


def test_overnight_outage_uses_dated_close_once(outage):
    tickers = ["AAPL", "BRK-B", "AAPL"]
    expected = {"AAPL": (313.33, "USD"), "BRK-B": (313.33, "USD")}
    assert prices.refresh_all_prices(tickers=tickers) == expected
    assert prices.refresh_all_prices(tickers=tickers) == expected
    assert outage == ["AAPL,BRK.B"]
    assert prices.get_price_session("AAPL") == "close"
    assert prices.get_previous_close("AAPL") is None
    assert prices.get_price_as_of("AAPL") == "2026-08-10"
    assert prices.fetch_price("AAPL", regular_only=True)[0] is None


def test_rejected_close_falls_through_without_repeating_failed_batch(outage, monkeypatch):
    rows = [_tx_row("A", currency="HKD"), _tx_row("B", price="nan"),
            _tx_row("C", stamp="2026-08-11 16:00:00"), _tx_row("D", stamp="bad"),
            _tx_row("E", stamp="2026-08-10 15:45:00"), _tx_row("F", stamp="2026-07-01 16:00:00")]
    monkeypatch.setattr(prices, "_fetch_tencent_raw", lambda _: "\n".join(rows))
    monkeypatch.setattr(prices, "_fetch_yfinance", lambda *a: (100, "USD", None))
    assert prices.refresh_all_prices(tickers=list("ABCDEF")) == {s: (100, "USD") for s in "ABCDEF"}
    assert outage == ["A,B,C,D,E,F"]


def test_live_night_kept_during_partial_outage(outage, monkeypatch):
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", lambda _: [{"quote": _quote(
        current_night_session=315, timestamp_night_session=_ms(2026, 8, 10, 22))}])
    quotes = prices.refresh_all_prices(tickers=["AAPL", "MSFT"])
    assert quotes == {"AAPL": (315, "USD"), "MSFT": (313.33, "USD")}
    assert prices.get_price_session("MSFT") == "close"


def test_pre_market_still_uses_yahoo_if_xueqiu_unavailable(outage, monkeypatch):
    monkeypatch.setattr(prices, "_ny_now", lambda: datetime.datetime(2026, 8, 11, 7, tzinfo=NY))
    monkeypatch.setattr(prices, "_fetch_yfinance", lambda *a: (320, "USD", 313.33))
    assert prices.refresh_all_prices(tickers=["MSFT"]) == {"MSFT": (320, "USD")}
    assert outage == ["MSFT"]


def test_missing_reference_keeps_xueqiu_price_if_yahoo_fails(outage, monkeypatch):
    monkeypatch.setattr(prices, "_ny_now", lambda: datetime.datetime(2026, 8, 11, 7, tzinfo=NY))
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", lambda _: [{"quote": _quote()}])
    assert prices.refresh_all_prices(tickers=["AAPL"]) == {"AAPL": (313.33, "USD")}
    assert prices.get_previous_close("AAPL") is None
    assert prices.get_price_as_of("AAPL") == "2026-08-10"


def _sina_row(symbol="aapl", night="315.00", stamp=None, close="Aug 10 04:00PM EDT",
              label="Aug 10 10:15PM EDT"):
    fields = [""] * 38
    fields[0], fields[1], fields[21] = "Example", "313.33", night
    fields[24], fields[25], fields[26] = label, close, "312.41"
    fields[37] = str(stamp or _ms(2026, 8, 10, 22, 15) // 1000)
    return f'var hq_str_gb_{symbol}="' + ",".join(fields) + '";'


def test_overnight_secondary_prices_include_reference(outage, monkeypatch):
    calls = []

    def batch(symbols):
        calls.append(symbols)
        return "\n".join([_sina_row(), _sina_row("brk$b", "311"), _sina_row("other")])

    monkeypatch.setattr(prices, "_fetch_sina_raw", batch)
    monkeypatch.setattr(prices._time, "time", lambda: prices._ny_now().timestamp())
    q = prices.refresh_all_prices(tickers=["AAPL", "BRK-B", "MSFT"])
    assert q == {"AAPL": (315, "USD"), "BRK-B": (311, "USD"), "MSFT": (313.33, "USD")}
    assert calls == ["gb_aapl,gb_brk$b,gb_msft"]
    assert prices.get_previous_close("AAPL") == 313.33
    assert prices.get_price_as_of("AAPL") == "2026-08-11"
    assert prices.get_price_session("AAPL") == "night"
    assert prices.get_previous_close("MSFT") is None
    assert prices.fetch_price("AAPL", regular_only=True)[0] is None


@pytest.mark.parametrize("bad", [
    {"night": "nan"}, {"night": "0"}, {"night": "31.50"}, {"close": "Aug 07 04:00PM EDT"},
    {"label": "Aug 10 07:59PM EDT"}, {"label": "Aug 10 10:15PM EST"},
    {"stamp": _ms(2026, 8, 10, 19, 59)//1000}, {"stamp": _ms(2026, 8, 11, 1)//1000},
])
def test_reject_bad_overnight_print(outage, monkeypatch, bad):
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row(**bad))
    assert prices.fetch_price("AAPL") == (313.33, "USD")
    assert prices.get_previous_close("AAPL") is None


def test_overnight_after_midnight_and_incomplete_primary(outage, monkeypatch):
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", lambda _: [{"quote": _quote()}])
    monkeypatch.setattr(prices, "_ny_now", lambda: datetime.datetime(2026, 8, 11, 2, tzinfo=NY))
    monkeypatch.setattr(prices._time, "time", lambda: prices._ny_now().timestamp())
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row())
    assert prices.fetch_price("AAPL") == (315, "USD")
    assert prices.get_previous_close("AAPL") == 313.33
    assert prices.get_price_session("AAPL") == "night"


@pytest.mark.parametrize("feed", ["sina", "yahoo"])
def test_overnight_holdings_complete_daily_with_fills(outage, monkeypatch, tmp_path, feed):
    from backend.services import portfolio_calendar as cal, portfolio_db as db, portfolio_daily, portfolio_fmp
    from backend.routers import portfolio as api

    now = datetime.datetime(2026, 12, 22, 23, 30, tzinfo=NY)
    monkeypatch.setattr(prices, "_ny_now", lambda: now)
    monkeypatch.setattr(prices._time, "time", lambda: now.timestamp())
    monkeypatch.setattr(cal, "now_cn", lambda: now.astimezone(cal.CN))
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row(
        stamp=_ms(2026, 12, 22, 23, 5)//1000, label="Dec 22 11:05PM EST", close="Dec 22 04:00PM EST"))
    if feed == "yahoo":
        monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: "")
        monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda _: [_yahoo_row(
            overnightMarketTime=_ms(2026, 12, 22, 23, 5)//1000,
            regularMarketTime=_ms(2026, 12, 22, 16)//1000)])
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "night.db"))
    monkeypatch.setattr(db, "PORTFOLIOS", [])
    monkeypatch.setattr(db, "get_dcf_valuations", lambda: {})
    monkeypatch.setattr(prices, "get_fx_rates", lambda **kw: {"USD": 7, "CNY": 1})
    monkeypatch.setattr(portfolio_fmp, "fetch_all_industries", lambda *a, **kw: {})
    db.init_db()
    with db.get_conn() as c:
        db.upsert_account_setting(c, "demo", "cost", cost_method="average")
        db.upsert_position(c, "AAPL", "Example", "美股", "demo", "USD", 15, 300)
        c.execute("UPDATE positions SET created_at='2026-08-01'")
        portfolio_daily.record(c, "local", "demo", "AAPL", "美股", "USD", 5, 314, 1)
        db.compute_capital(c, {"CNY": 1, "USD": 7})
    response = api.get_enriched_holdings("local")
    assert response["summary"]["daily_missing"] == 0
    assert response["summary"]["daily_pnl_cny"] == pytest.approx((10 * 1.67 + 5 * 1 - 1) * 7)
    assert response["holdings"][0]["price_session"] == "night"


def test_new_year_sunday_night_uses_december_close(outage, monkeypatch):
    now = datetime.datetime(2027, 1, 3, 21, tzinfo=NY)
    monkeypatch.setattr(prices, "_ny_now", lambda: now)
    monkeypatch.setattr(prices._time, "time", lambda: now.timestamp())
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row(
        stamp=_ms(2027, 1, 3, 20, 45)//1000, label="Jan 03 08:45PM EST", close="Dec 31 04:00PM EST"))
    assert prices.fetch_price("AAPL") == (315, "USD")
    assert prices.get_price_as_of("AAPL") == "2027-01-04"
    assert prices.get_previous_close("AAPL") == 313.33


def test_broken_primary_row_does_not_block_night_feed(outage, monkeypatch):
    monkeypatch.setattr(prices, "_fetch_xueqiu_raw", lambda _: [None])
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row())
    assert prices.fetch_price("AAPL") == (315, "USD")


def test_night_feed_error_keeps_close_without_replaying_pnl(outage, monkeypatch):
    def unavailable(_):
        raise TimeoutError
    monkeypatch.setattr(prices, "_fetch_sina_raw", unavailable)
    assert prices.fetch_price("AAPL") == (313.33, "USD")
    assert prices.get_price_session("AAPL") == "close"
    assert prices.get_previous_close("AAPL") is None


def _yahoo_row(**overrides):
    row = dict(symbol="AAPL", currency="USD", marketState="OVERNIGHT",
               regularMarketPrice=313.33, regularMarketPreviousClose=312.41,
               regularMarketTime=_ms(2026, 8, 10, 16)//1000,
               overnightMarketPrice=315, overnightMarketTime=_ms(2026, 8, 10, 22, 50)//1000)
    return {**row, **overrides}


def test_yahoo_night_batch_uses_current_session_and_close(outage, monkeypatch):
    requests = []
    def batch(symbols):
        requests.append(symbols)
        return [None, _yahoo_row(), _yahoo_row(symbol="BRK-B"), _yahoo_row(symbol="EXTRA")]
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", batch)
    monkeypatch.setattr(prices._time, "time", lambda: prices._ny_now().timestamp())
    symbols = ["AAPL", "BRK.B", "MSFT", "AAPL"]
    marks = prices.refresh_all_prices(tickers=symbols)
    assert marks == {"AAPL": (315, "USD"), "BRK.B": (315, "USD"), "MSFT": (313.33, "USD")}
    assert requests == ["AAPL,BRK-B,MSFT"]
    assert outage == ["MSFT"]
    assert prices.get_price_session("AAPL") == "night"
    assert prices.get_price_source("AAPL") == "yahoo_night"
    assert prices.get_price_as_of("AAPL") == "2026-08-11"
    assert prices.get_previous_close("AAPL") == 313.33
    assert prices.get_previous_close("MSFT") is None
    assert prices.fetch_price("AAPL", regular_only=True)[0] is None


@pytest.mark.parametrize("overrides", [
    dict(overnightMarketTime=_ms(2026, 8, 10, 19, 59)//1000),
    dict(overnightMarketTime=_ms(2026, 8, 10, 3, 59)//1000),
    dict(overnightMarketTime=_ms(2026, 8, 10, 23, 10)//1000),
    dict(regularMarketTime=_ms(2026, 8, 7, 16)//1000),
    dict(regularMarketTime=_ms(2026, 8, 10, 15)//1000),
    dict(currency="CAD"), dict(marketState="POSTPOST"), dict(symbol="OTHER"),
    dict(overnightMarketPrice=float("nan")), dict(regularMarketPrice=0),
    dict(overnightMarketPrice=45), dict(overnightMarketTime=None),
])
def test_yahoo_invalid_never_replays_prior_move(outage, monkeypatch, overrides):
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda _: [_yahoo_row(**overrides)])
    assert prices.fetch_price("AAPL") == (313.33, "USD")
    assert prices.get_previous_close("AAPL") is None


def test_yahoo_overnight_year_roll_after_midnight(outage, monkeypatch):
    now = datetime.datetime(2027, 1, 4, 1, tzinfo=NY)
    monkeypatch.setattr(prices, "_ny_now", lambda: now)
    monkeypatch.setattr(prices._time, "time", lambda: now.timestamp())
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda _: [_yahoo_row(
        overnightMarketTime=_ms(2027, 1, 3, 23)//1000,
        regularMarketTime=_ms(2026, 12, 31, 16)//1000)])
    assert prices.fetch_price("AAPL") == (315, "USD")
    assert prices.get_price_as_of("AAPL") == "2027-01-04"
    assert prices.get_previous_close("AAPL") == 313.33


def test_yahoo_outage_still_uses_sina(outage, monkeypatch):
    def fail(_):
        raise TimeoutError
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", fail)
    monkeypatch.setattr(prices, "_fetch_sina_raw", lambda _: _sina_row())
    assert prices.fetch_price("AAPL") == (315, "USD")
    assert prices.get_price_source("AAPL") == "sina_night"


@pytest.mark.parametrize("hour,expected", [(13, 315), (12, None), (16, None)])
def test_overnight_after_christmas_uses_early_regular_close(outage, monkeypatch, hour, expected):
    now = datetime.datetime(2026, 12, 27, 21, tzinfo=NY)
    monkeypatch.setattr(prices, "_ny_now", lambda: now)
    monkeypatch.setattr(prices._time, "time", lambda: now.timestamp())
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda _: [_yahoo_row(
        overnightMarketTime=_ms(2026, 12, 27, 20, 50)//1000,
        regularMarketTime=_ms(2026, 12, 24, hour)//1000)])
    assert prices.fetch_price("AAPL")[0] == expected
    assert prices.get_previous_close("AAPL") == (313.33 if expected else None)


def test_no_overnight_request_for_christmas_or_snapshot(outage, monkeypatch):
    calls = []
    monkeypatch.setattr(prices, "_ny_now", lambda: datetime.datetime(2026, 12, 24, 21, tzinfo=NY))
    monkeypatch.setattr(prices, "_fetch_yahoo_night_raw", lambda syms: calls.append(syms))
    prices.fetch_price("AAPL")
    prices.fetch_price("AAPL", regular_only=True)
    assert not calls
