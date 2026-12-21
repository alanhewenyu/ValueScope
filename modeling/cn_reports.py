"""Bound Eastmoney requests to the dates used in the annual model and TTM."""
import logging

import pandas as pd

logger = logging.getLogger(__name__)
_URL = "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/"


def _dates(rows, years):
    available = sorted({str(row["REPORT_DATE"])[:10] for row in rows}, reverse=True)
    # Retain two prior same-quarter comparatives, even if a quarter is absent.
    annual = [day for day in available if day.endswith("-12-31")][:years + 1]
    latest = int(available[0][:4])
    return [day for day in available if day in annual or int(day[:4]) >= latest - 2]


def _recent(symbol, statement, years):
    from akshare.stock.finance.stock_three_report_em import _stock_balance_sheet_by_report_ctype_em
    from akshare.utils import http

    params = {"companyType": _stock_balance_sheet_by_report_ctype_em(symbol=symbol),
              "reportDateType": "0", "code": symbol}

    def load(endpoint, **extra):
        response = http.get(_URL + statement + endpoint, params={**params, **extra}, timeout=12)
        response.raise_for_status()
        return response.json()["data"]

    days = _dates(load("DateAjaxNew"), years)
    rows = []
    for start in range(0, len(days), 5):
        rows.extend(load("AjaxNew", reportType="1", dates=",".join(days[start:start + 5])))
    result = pd.DataFrame(rows)
    returned = result["REPORT_DATE"].astype(str).str[:10]
    if set(returned) != set(days) or returned.duplicated().any() or "REPORT_TYPE" not in result:
        raise ValueError("Unexpected financial statement coverage")
    return result.sort_values("REPORT_DATE", ascending=False).reset_index(drop=True)


def reports(symbol, statement, period, years, fallback):
    if period == "annual":
        try:
            return _recent(symbol, statement, years)
        except Exception as exc:
            # Older AKShare versions or a provider schema change can still
            # use the public full-history loader without losing data.
            logger.info("Full %s history for %s (%s)", statement, symbol, type(exc).__name__)
    return fallback(symbol=symbol)
