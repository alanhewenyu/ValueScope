from concurrent.futures import ThreadPoolExecutor
import time

import pandas as pd
import pytest

from backend import cache, hk_reports, market_fx, persistent_cache
from modeling import akshare_hk_data as hk, cn_reports, data


def report(day="2025-09-30"):
    row = {"Period": "2025Q3(TTM)", "Date": day, "Reported Currency": "CNY",
           "Revenue": 100, "EBIT": -1, "Invested Capital": 32, "Net Income": 0}
    return {"summary": pd.DataFrame({"TTM": row}), "ttm_end_date": day,
            "ttm_latest_quarter": "Q3"}


def select(monkeypatch, yahoo, east, previous=None, cloud=False):
    monkeypatch.setattr(data, "_is_cloud_mode", lambda: cloud)
    def fetch(hk_use_akshare):
        if hk_use_akshare and east is None:
            raise TimeoutError()
        return east if hk_use_akshare else yahoo
    return hk_reports.latest(fetch, "0700.HK", previous)


def test_choose_fresher_and_preserve_on_outage(monkeypatch):
    old = report("2025-06-30")
    new = report()
    new["_hk_annual_cashflow"] = True
    result = select(monkeypatch, old, new)
    meta = result["_freshness_info"]
    assert result is new and meta["data_source"] == "eastmoney"
    assert meta["compared"] and meta["annual_cashflow"] and not meta["is_stale"]
    result = select(monkeypatch, old, None, result)
    assert result is new and result["_freshness_info"]["retained"]
    assert result["_recheck_at"] <= time.time() + hk_reports.RETRY


@pytest.mark.parametrize("cloud", [True, False])
def test_same_date_prefers_configured_source(monkeypatch, cloud):
    yahoo, east = report(), report()
    assert select(monkeypatch, yahoo, east, cloud=cloud) is (east if cloud else yahoo)


@pytest.mark.parametrize("problem", ["incomplete", "nan", "date", "missing"])
def test_do_not_adopt_incomplete_newer_report(monkeypatch, problem):
    old, new = report("2025-06-30"), report()
    if problem == "incomplete":
        new["_hk_incomplete"] = True
    if problem == "nan":
        new["summary"].loc["EBIT", "TTM"] = float("nan")
    if problem == "date":
        new["ttm_end_date"] = "2025-03-31"
    if problem == "missing":
        del new["ttm_latest_quarter"]
    result = select(monkeypatch, old, new)
    assert result is old and result["_freshness_info"]["expected_period"] == "2025-09-30"
    assert select(monkeypatch, None, new) is None


@pytest.mark.parametrize("sign", [-1, 1])
def test_capex_and_missing_cashflows(sign):
    rows = pd.DataFrame([
        (day, kind, item, val) for day, kind, purchase in [
            ("2025-09-30", "003", 14), ("2024-12-31", "001", 18), ("2024-09-30", "003", 10)]
        for item, val in [("005005", sign * purchase), ("005007", -2), ("001009", 4)]
    ], columns=["REPORT_DATE", "DATE_TYPE_CODE", "STD_ITEM_CODE", "AMOUNT"])
    result = hk._compute_hk_ttm_cashflow("0700.HK", rows)
    assert result["investmentsInPropertyPlantAndEquipment"] == -24
    assert hk._compute_hk_ttm_cashflow("0700.HK", rows.drop(index=2)) is None
    rows.loc[6:, "REPORT_DATE"] = "2023-09-30"
    assert hk._compute_hk_ttm_cashflow("0700.HK", rows) is None


def test_fx_coalesces_and_respects_disk_expiry(monkeypatch):
    calls, disk = [], {}
    monkeypatch.setattr(cache, "_store", {})
    monkeypatch.setattr(persistent_cache, "get_with_age", disk.get)
    monkeypatch.setattr(persistent_cache, "put", lambda k, v, ttl: disk.update({k: (v, 0)}))
    def quote(*args):
        calls.append(args)
        time.sleep(.01)
        return 1.2
    monkeypatch.setattr(market_fx, "_public_quote", quote)
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(lambda _: market_fx.conversion("CNY", "HKD"), range(6))) == [1.2] * 6
    cache._store.clear()
    assert market_fx.conversion("HKD", "CNY") == pytest.approx(1 / 1.2)
    assert len(calls) == 1
    cache._store.clear()
    disk[next(iter(disk))] = (1.3, 1801)
    assert market_fx.conversion("CNY", "HKD") == 1.2 and len(calls) == 2


def test_bad_fx_not_cached(monkeypatch):
    from modeling import yfinance_data
    monkeypatch.setattr(cache, "_store", {})
    monkeypatch.setattr(persistent_cache, "get_with_age", lambda k: None)
    monkeypatch.setattr(persistent_cache, "put", lambda *a: pytest.fail("invalid quote persisted"))
    monkeypatch.setattr(yfinance_data, "fetch_forex_yfinance", lambda *a: float("nan"))
    monkeypatch.setattr(data, "fetch_forex_akshare", lambda *a: -1)
    assert market_fx.conversion("CNY", "HKD") is None
    assert market_fx.conversion("CNY", "CNY") is None
    assert not cache._store


def test_annual_window_and_ttm_comparatives(monkeypatch):
    rows = [{"REPORT_DATE": f"{year}-{end} 00:00:00"} for year in range(1999, 2026)
            for end in ("03-31", "06-30", "09-30", "12-31")][:-1]
    days = cn_reports._dates(rows, 5)
    assert len(days) == 15 and days[0] == "2025-09-30"
    assert "2019-12-31" in days and "2023-09-30" in days
    monkeypatch.setattr(cn_reports, "_recent", lambda *a: 1 / 0)
    assert cn_reports.reports("SH600519", "lrb", "annual", 5, lambda symbol: symbol) == "SH600519"


def test_unknown_currency_is_never_assumed_hkd(monkeypatch):
    monkeypatch.setattr(hk, "_currency_cache", {})
    class Empty:
        def json(self):
            return {"result": None}
    monkeypatch.setattr(hk.requests, "get", lambda *a, **kw: Empty())
    with pytest.raises(ValueError):
        hk._detect_hk_currency("00700")
    assert not hk._currency_cache


def test_unusable_interim_report_disclosed(monkeypatch):
    annual = report("2024-12-31")
    annual["summary"].loc["Period", "TTM"] = "FY"
    annual["_hk_latest_seen"] = "2025-09-30"
    result = select(monkeypatch, report("2025-06-30"), annual)
    assert result["_freshness_info"]["is_stale"]
    assert result["_freshness_info"]["expected_period"] == "2025-09-30"
