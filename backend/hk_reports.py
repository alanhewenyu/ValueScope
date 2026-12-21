"""Pick one complete HK data set. Never splice an interim income statement into a FY."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import logging
import math
import threading
import time

logger = logging.getLogger(__name__)
# Cold crawls should not start a second set of upstream requests for every ticker.
_comparisons = threading.BoundedSemaphore(4)
RECHECK = 4 * 3600
RETRY = 15 * 60


def period(data):
    try:
        column = data["summary"].iloc[:, 0]
        stamp = date.fromisoformat(str(column["Date"])[:10])
        return stamp if stamp <= date.today() else None
    except (TypeError, AttributeError, ValueError, KeyError, IndexError):
        return None


def usable(data, stamp):
    if stamp is None:
        return False
    try:
        col = data["summary"].iloc[:, 0]
        if "TTM" in str(col["Period"]):
            if data.get("ttm_end_date") != stamp.isoformat() or not data.get("ttm_latest_quarter"):
                return False
        currency = str(col["Reported Currency"])
        if len(currency) != 3 or not currency.isalpha() or not currency.isupper():
            return False
        if not all(math.isfinite(float(col[k])) for k in
                ("Revenue", "EBIT", "Invested Capital", "Net Income")):
            return False
        return not data.get("_hk_incomplete")
    except (ValueError, TypeError, KeyError):
        return False


def latest(fetch, ticker, previous=None):
    from modeling.data import _is_cloud_mode
    prefer_ak = _is_cloud_mode()

    def load(use_ak):
        try:
            return fetch(hk_use_akshare=use_ak)
        except Exception as exc:
            logger.warning("HK statements for %s unavailable (%s)", ticker, type(exc).__name__)
            return None

    if _comparisons.acquire(blocking=False):
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                alternate = worker.submit(load, not prefer_ak)
                primary = load(prefer_ak)
                other = alternate.result()
        finally:
            _comparisons.release()
    else:
        primary = load(prefer_ak)
        other = None if usable(primary, period(primary)) else load(not prefer_ak)

    sources = ("eastmoney", "yahoo") if prefer_ak else ("yahoo", "eastmoney")
    choices = []
    observed = []
    for feed, data in zip(sources, (primary, other)):
        stamp = period(data)
        if stamp:
            observed.append(stamp)
            try:
                latest_day = date.fromisoformat(data.get("_hk_latest_seen", ""))
                if latest_day <= date.today():
                    observed.append(latest_day)
            except (TypeError, ValueError):
                pass
        if usable(data, stamp):
            choices.append((stamp, feed, data))
    verified = len(choices) == 2
    # A temporary failure on the fresher feed must not regress an existing period.
    if previous and usable(previous, period(previous)):
        choices.append((period(previous), previous["_freshness_info"]["data_source"], previous))
    if not choices:
        return None
    stamp, feed, data = max(choices, key=lambda row: row[0])
    latest_seen = max(observed + [stamp])
    stale = stamp < latest_seen
    data["_freshness_info"] = {
        "data_source": feed,
        "as_of": stamp.isoformat(),
        "is_stale": stale,
        "expected_period": latest_seen.isoformat() if stale else None,
        "compared": verified,
        "retained": data is previous,
        "missing_fixed_capex": bool(data.get("_hk_missing_fixed_capex")),
        "annual_cashflow": bool(data.get("_hk_annual_cashflow")),
    }
    data["_recheck_at"] = time.time() + (RECHECK if verified and not stale and data is not previous else RETRY)
    return data
