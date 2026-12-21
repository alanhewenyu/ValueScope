"""Read-only DCF checks. Run with python -m backend.smoke_valuation [base URL].

Default target is localhost. Supply FMP_API_KEY only on the local backend to
also check AAPL and 6758.T. Never include credentials in logs or query strings.
"""
import math
import os
import re
import sys
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests


def check(base, ticker, key=""):
    started = monotonic()

    def api(path, body=None):
        before = monotonic()
        response = requests.request(
            "POST" if body else "GET", f"{base}/api/{path}", json=body,
            timeout=(8, 100), allow_redirects=False,
        )
        if body or monotonic() - before > 5:
            timings_header = response.headers.get("Server-Timing", "")
            phases = re.findall(r"(?:^|, *)(([a-z_]+);dur=[0-9.]+)", timings_header)
            allowed = {"app", "total", "financials", "profile", "shares", "fx", "wacc",
                       "forecast", "grid", "wacc_grid", "reverse"}
            stages = " ".join(item for item, name in phases if name in allowed)
            print(f"{ticker} {path} HTTP {response.status_code} {monotonic()-before:.2f}s {stages}", flush=True)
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
        defaults = api(f"valuation/dcf-defaults/{ticker}")
        inputs = defaults["suggested"]
        financials = api(f"stock/financials/{ticker}")
        if not financials["summary"]["columns"]:
            raise ValueError("missing financials")
        if not api(f"analysis/scores/{ticker}")["dimensions"]:
            raise ValueError("missing scores")
        wacc = api(f"valuation/wacc/{ticker}")["wacc"]
        if not 0 < wacc < 1:
            raise ValueError("invalid WACC")
        inputs["wacc"] = wacc * 100
        if not api(f"valuation/buffett/{ticker}").get("available"):
            raise ValueError("Buffett estimate unavailable")

    timings = []
    for attempt in range(2):
        if attempt:
            sleep(8)
        click = monotonic()
        result = api("valuation/dcf", dict(inputs, ticker=ticker))
        timings.append(monotonic() - click)
        if key or timings[-1] <= 5:
            break
    period = ""
    if not key and ticker.endswith(".HK"):
        summary = financials["summary"]
        period = str(summary["data"][summary["index"].index("Date")][0])[:10]
        for payload in (financials, defaults, result):
            info = payload.get("freshness") or {}
            if not period or info.get("as_of") != period or info.get("is_stale") or info.get("retained"):
                raise ValueError("missing, stale or inconsistent report")
            if payload.get("ttm_end_date") and payload["ttm_end_date"] != period:
                raise ValueError("TTM date mismatch")
        if ticker == "0700.HK" and period < "2026-09-30":
            raise ValueError("Tencent report regressed")
    if result["ticker"].upper() != ticker or not result["forecast_table"]:
        raise ValueError("incomplete valuation")
    if not math.isfinite(result["dcf_price_converted"]) or not (result["market_price"] > 0):
        raise ValueError("missing price")
    if result["currency"] != result["reported_currency"] and not (result["forex_rate"] > 0):
        raise ValueError("missing FX rate")
    if not result["sensitivity"]["growth_margin"]["table"] or not result["sensitivity"]["wacc"]["results"]:
        raise ValueError("missing sensitivity analysis")
    if len(timings) == 2 and min(timings) > 5:
        raise ValueError(f"slow DCF twice ({timings[0]:.1f}s, {timings[1]:.1f}s)")
    print(f"PASS {ticker} total={monotonic()-started:.1f}s dcf={timings[-1]:.1f}s {period}", flush=True)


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
