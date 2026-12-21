"""Exercise real FastAPI dispatch and calculation, with no live market requests."""
import math

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import valuation, auth
from backend import data_cache, persistent_cache
from modeling import akshare_hk_data, data, freshness


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(valuation.router, prefix="/api/valuation")
    app.include_router(auth.router, prefix="/api/auth")
    return TestClient(app)


def test_browser_dcf_route(client, monkeypatch):
    # A single synthetic balance sheet. Leave the actual DCF, reverse DCF
    # and both sensitivity calculations in the HTTP path.
    row = {"Revenue": 1000, "EBIT": 220, "Invested Capital": 500,
           "(-) Cash & Equivalents": 90, "(-) Total Investments": 20,
           "(+) Total Debt": 40, "Minority Interest": 1, "Reported Currency": "CNY",
           "Revenue Growth (%)": -4, "Total Reinvestment": 30}
    financials = {"summary": pd.DataFrame({"2025": row}), "average_tax_rate": .25}
    profile = {"country": "China", "currency": "CNY", "companyName": "Example",
               "marketCap": 1000, "outstandingShares": 100, "price": 10}
    monkeypatch.setattr(valuation, "get_historical_financials", lambda *a: financials)
    monkeypatch.setattr(valuation, "cached_get_profile", lambda *a: profile)
    monkeypatch.setattr(valuation, "get_company_share_float", lambda *a, **kw: profile)
    monkeypatch.setattr(valuation, "calculate_wacc", lambda *a, **kw: (.06, .05, {}))
    payload = dict(ticker="600519.SS", revenue_growth_1=-4, revenue_growth_2=7.7,
                   ebit_margin=22, convergence=5, revenue_invested_capital_ratio_1=2,
                   revenue_invested_capital_ratio_2=2.6, revenue_invested_capital_ratio_3=2.1,
                   wacc=6, tax_rate=25.4, ronic_match_wacc=False)
    url = "/api/valuation/dcf"
    res = client.post(url, json=payload)
    assert res.status_code == 200, res.text
    metrics = res.headers["server-timing"]
    for name in ("financials", "profile", "shares", "fx", "forecast", "grid", "wacc_grid", "reverse", "total"):
        assert name + ";dur=" in metrics
    out = res.json()
    assert out["ticker"] == payload["ticker"]
    assert math.isfinite(out["dcf_price"]) and out["dcf_price"] > 0
    assert out["forecast_table"] and out["sensitivity"]["wacc"]["results"]
    grid = out["sensitivity"]["growth_margin"]
    assert len(grid["table"]) == len(grid["growth_rates"]) > 0
    assert len(grid["table"][0]) == len(grid["margins"]) > 0
    assert client.post(url, json={**payload, "wacc": 9}).json()["dcf_price"] < out["dcf_price"]
    from modeling import yfinance_data
    monkeypatch.setattr(yfinance_data, "fetch_forex_yfinance", lambda *a: None)
    monkeypatch.setattr(data, "fetch_forex_akshare", lambda *a: None)
    monkeypatch.setattr(valuation, "conversion", lambda *a: None)
    profile["currency"] = "HKD"
    assert client.post(url, json=payload).status_code == 503
    profile["currency"] = "CNY"
    profile["outstandingShares"] = 0
    assert client.post(url, json=payload).status_code == 503
    invalid = client.post(url, json={"ticker": "600519.SS"})
    assert invalid.status_code == 422
    assert all(e["loc"][0] == "body" for e in invalid.json()["detail"])


def test_register_login_and_me(client, monkeypatch, tmp_path):
    monkeypatch.setenv("VS_DB_PATH", str(tmp_path / "test.db"))
    auth._init_users_table()
    credentials = {"email": "demo@example.invalid", "password": "test-local-only"}
    registered = client.post("/api/auth/register", json=credentials)
    assert registered.status_code == 200
    login = client.post("/api/auth/login", json=credentials)
    assert login.status_code == 200
    me = client.get("/api/auth/me", headers={"Authorization": "Bearer " + login.json()["token"]})
    assert me.status_code == 200 and me.json()["email"] == credentials["email"]
    assert client.post("/api/auth/register", json=credentials).status_code == 409


@pytest.mark.parametrize("translated", [False, True])
def test_hk_report_contract(monkeypatch, translated):
    cols = (["报告期", "报告期类型代码", "项目代码", "金额"] if translated else
            ["REPORT_DATE", "DATE_TYPE_CODE", "STD_ITEM_CODE", "AMOUNT"])

    class Provider:
        @staticmethod
        def stock_financial_hk_report_em(code, statement, period, /):
            assert (code, statement, period) == ("00700", "利润表", "报告期")
            return pd.DataFrame([["2025-12-31", "001", "001", 123]], columns=cols)

    monkeypatch.setattr(akshare_hk_data, "_get_ak", lambda: Provider)
    report = akshare_hk_data.hk_report("00700", "利润表", "报告期")
    assert akshare_hk_data._get_fy_dates(report) == {"2025-12-31"}
    assert akshare_hk_data._pivot_report(report)[0]["2025-12-31"]["001"] == 123


@pytest.mark.parametrize("available", [False, True])
def test_hk_fallback_and_cache(monkeypatch, available):
    calls = []
    disk = {"finneg:0700.HK:annual": True}

    def fetch(*args, hk_use_akshare=None):
        calls.append(hk_use_akshare)
        row = {"Date": "2025-12-31", "Period": "FY", "Reported Currency": "HKD",
               "Revenue": 5, "EBIT": 1, "Net Income": 0, "Invested Capital": 7}
        return {"summary": pd.DataFrame({"2025": row})} if available and hk_use_akshare else None

    monkeypatch.setattr(data_cache, "_cache", {})
    monkeypatch.setattr(data, "_is_cloud_mode", lambda: False)
    monkeypatch.setattr(data, "get_historical_financials", fetch)
    monkeypatch.setattr(freshness, "check_data_freshness", lambda t, d, k: (d, {}))
    monkeypatch.setattr(persistent_cache, "get", disk.get)
    monkeypatch.setattr(persistent_cache, "put", lambda k, v, ttl: disk.update({k: v, "ttl": ttl}))
    for _ in range(2):
        result = data_cache.get_historical_financials("0700.HK", "annual", "", 5)
        assert bool(result) == available
    assert sorted(calls) == [False, True]
    assert disk["ttl"] == (data_cache._DISK_FIN_TTL if available else 300)


def test_hk_profit_uses_attributable_earnings(monkeypatch):
    rows = pd.DataFrame([
        [date, kind, code, label, amount]
        for date, kind, value in [("2026-09-30", "003", 8), ("2025-12-31", "001", -5),
                                  ("2025-09-30", "003", 3)]
        for code, label, amount in [("004025002", "股东应占溢利", value),
                                    (akshare_hk_data._IS_CODES["revenue"], "收入", 100),
                                    (akshare_hk_data._IS_CODES["operating"], "营业利润", 20)]
    ], columns=["REPORT_DATE", "DATE_TYPE_CODE", "STD_ITEM_CODE", "STD_ITEM_NAME", "AMOUNT"])
    monkeypatch.setattr(akshare_hk_data, "hk_report", lambda *a: rows)
    monkeypatch.setattr(akshare_hk_data, "_detect_hk_currency", lambda *a: "CNY")
    fy, _, full = akshare_hk_data.fetch_akshare_hk_income_statement("0700.HK")
    assert fy[0]["netIncome"] == -5
    assert akshare_hk_data._compute_hk_ttm_income("0700.HK", full)["netIncome"] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_quote_provider_renames(legacy):
    class Provider:
        pass

    for current, old in [("stock_zh_a_hist_sina", "stock_zh_a_daily"),
                         ("index_zh_daily_sina", "stock_zh_index_daily"),
                         ("stock_hk_hist_em", "stock_hk_hist")]:
        setattr(Provider, old if legacy else current, str)
        assert data._ak_endpoint(Provider, current, old) is str


def test_password_reset_without_sending_mail(client, monkeypatch, tmp_path):
    import re
    import requests
    from types import SimpleNamespace

    monkeypatch.setenv("VS_DB_PATH", str(tmp_path / "reset.db"))
    auth._init_users_table()
    credentials = {"email": "demo@example.invalid", "password": "test-only-password"}
    assert client.post("/api/auth/register", json=credentials).status_code == 200
    mail = {}

    def fake_send(url, **kwargs):
        mail.update(kwargs["json"])
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(auth, "RESEND_API_KEY", "mock")
    monkeypatch.setattr(requests, "post", fake_send)
    assert client.post("/api/auth/forgot-password", json={"email": credentials["email"]}).status_code == 200
    token = re.search(r'reset=([a-f0-9]+)', mail["html"])[1]
    change = {"token": token, "password": "test-only-replacement"}
    assert client.post("/api/auth/reset-password", json=change).status_code == 200
    assert client.post("/api/auth/reset-password", json=change).status_code == 400
    assert client.post("/api/auth/login", json=credentials).status_code == 401
    credentials["password"] = change["password"]
    assert client.post("/api/auth/login", json=credentials).status_code == 200


@pytest.mark.parametrize("growth,margin,convergence,ratio", [(8, 22, 5, 2), (-9, -5, 10, 0), (0, 0, 1, 1)])
def test_price_only_scenarios_match_full_forecasts(growth, margin, convergence, ratio):
    from modeling.dcf import calculate_dcf, sensitivity_analysis, wacc_sensitivity_analysis

    base = {"Revenue": 1000, "EBIT": 220, "Invested Capital": 500, "Average Tax Rate": .25,
            "(-) Cash & Equivalents": 90, "(-) Total Investments": 20, "Outstanding Shares": 1e7,
            "(+) Total Debt": 40, "Minority Interest": 1, "Reported Currency": "CNY",
            "Revenue Growth (%)": -4, "Total Reinvestment": 30}
    params = dict(base_year=2025, forecast_year_1=2026, fy_end_month=3,
                  revenue_growth_1=growth, revenue_growth_2=6, ebit_margin=margin,
                  convergence=convergence, revenue_invested_capital_ratio_1=ratio,
                  revenue_invested_capital_ratio_2=2, revenue_invested_capital_ratio_3=3,
                  tax_rate=25, wacc=7, ronic=.08, risk_free_rate=.02)
    args = ({}, {}, {"country": "Hong Kong"})
    forecast = calculate_dcf(base, params, *args)
    table = forecast["dcf_table"]
    assert len(table) == 12 and table.iloc[0]["Year"] == "FY2025"
    assert table.iloc[1]["Year"] == 2026 and pd.isna(table.iloc[-1]["PV (FCFF)"])
    assert forecast["pv_cf_next_10_years"] == pytest.approx(table["PV (FCFF)"].iloc[1:11].sum())
    assert calculate_dcf(base, params, *args, include_table=False)["dcf_table"] is None
    grid = sensitivity_analysis(base, params, *args)
    assert grid.shape == (11, 11)
    for x in grid.index:
        for y in grid.columns:
            p = dict(params, revenue_growth_2=x, ebit_margin=y)
            assert grid.loc[x, y] == pytest.approx(calculate_dcf(base, p, *args)["price_per_share"])
    rates, _ = wacc_sensitivity_analysis(base, params, *args)
    for rate, price in rates.items():
        assert price == pytest.approx(calculate_dcf(base, dict(params, wacc=rate), *args)["price_per_share"])


def test_public_warmup_is_bounded_and_tolerates_failure(monkeypatch):
    calls = []

    def load(symbol, apikey):
        calls.append((symbol, apikey))
        if symbol == "0700.HK":
            raise TimeoutError()

    class Stop:
        def wait(self, timeout):
            return False

    monkeypatch.setattr(valuation, "get_wacc", load)
    stop = Stop()
    valuation.warm_examples(stop)
    assert calls == [("0700.HK", ""), ("600519.SS", ""), ("300750.SZ", "")]
    stop.wait = lambda seconds: True
    valuation.warm_examples(stop)
    assert len(calls) == 3
