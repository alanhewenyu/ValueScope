"""Read-only DCF checks. Run with python -m backend.smoke_valuation [base URL].

Default target is localhost. Supply FMP_API_KEY only on the local backend to
also check AAPL and 6758.T. Never include credentials in logs or query strings.
"""
import math
import os
import sys
from time import monotonic
from urllib.parse import urlsplit

import requests


def check(base, ticker, key=""):
    started = monotonic()

    def api(path, body=None):
        response = requests.request(
            "POST" if body else "GET", f"{base}/api/{path}", json=body,
            timeout=(8, 100), allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError(f"{path} HTTP {response.status_code}")
        return response.json()

    if key:
        # Fixed smoke inputs, not investment assumptions. Keys go in POST only.
        inputs = dict(apikey=key, revenue_growth_1=5, revenue_growth_2=5,
                      ebit_margin=20, convergence=5, revenue_invested_capital_ratio_1=2,
                      revenue_invested_capital_ratio_2=2, revenue_invested_capital_ratio_3=2,
                      wacc=8, tax_rate=25)
    else:
        inputs = api(f"valuation/dcf-defaults/{ticker}")["suggested"]
        if not api(f"stock/financials/{ticker}")["summary"]["columns"]:
            raise ValueError("missing financials")
        if not api(f"analysis/scores/{ticker}")["dimensions"]:
            raise ValueError("missing scores")
        wacc = api(f"valuation/wacc/{ticker}")["wacc"]
        if not 0 < wacc < 1:
            raise ValueError("invalid WACC")
        inputs["wacc"] = wacc * 100
        if not api(f"valuation/buffett/{ticker}").get("available"):
            raise ValueError("Buffett estimate unavailable")

    result = api("valuation/dcf", dict(inputs, ticker=ticker))
    if result["ticker"].upper() != ticker or not result["forecast_table"]:
        raise ValueError("incomplete valuation")
    if not math.isfinite(result["dcf_price_converted"]) or not (result["market_price"] > 0):
        raise ValueError("missing price")
    if result["currency"] != result["reported_currency"] and not (result["forex_rate"] > 0):
        raise ValueError("missing FX rate")
    if not result["sensitivity"]["growth_margin"]["table"] or not result["sensitivity"]["wacc"]["results"]:
        raise ValueError("missing sensitivity analysis")
    print(f"PASS {ticker} {monotonic()-started:.1f}s", flush=True)


def main():
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
    targets = {"600519.SS": "", "0700.HK": ""}
    key = os.getenv("FMP_API_KEY", "")
    if key and urlsplit(base).hostname in ("127.0.0.1", "localhost", "::1"):
        targets.update({"AAPL": key, "6758.T": key})
    else:
        print("SKIP US/JP (requires local target and FMP_API_KEY)")
    failed = False
    for ticker, api_key in targets.items():
        try:
            check(base, ticker, api_key)
        except Exception as exc:
            # Avoid exposing provider responses, URLs or keys in monitoring logs.
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            print(f"FAIL {ticker} {reason}", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
