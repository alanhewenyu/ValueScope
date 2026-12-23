"""Portfolio event feeds, isolated by ledger, user, holdings and provider key."""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import timedelta
import hashlib
import json
import logging
import os
from threading import Lock
from time import monotonic
from urllib.parse import quote
from urllib.request import Request, urlopen

from backend.services.portfolio_calendar import now_cn
from backend.services.portfolio_db import get_conn, get_open_tickers

logger = logging.getLogger(__name__)
_cache = OrderedDict()
_pending = {}
_lock = Lock()
_MAX_ENTRIES = 128


def fetch(kind, path, user_id, apikey):
    apikey = apikey or os.environ.get("FMP_API_KEY", "")
    with closing(get_conn(path)) as conn:
        rows = get_open_tickers(conn, user_id=user_id)
    # Multiple brokers can have different names for the same symbol.
    holdings = sorted((r["ticker"], r["name"] or "", r["market"] or "") for r in rows if r["ticker"])
    today = now_cn().date()
    key = (kind, path, user_id, tuple(holdings), hashlib.sha256(apikey.encode()).digest(), today)
    with _lock:
        entry = _cache.get(key)
        if entry and entry[0] > monotonic():
            _cache.move_to_end(key)
            return entry[1]
        owner = key not in _pending
        if owner:
            _pending[key] = Future()
        job = _pending[key]
    if not owner:
        return job.result()

    try:
        groups = _group(holdings)
        data = _FEEDS[kind](groups, apikey, today)
        ttl = 600 if kind == "news" else 3600
        with _lock:
            _cache[key] = (monotonic() + (ttl if data else 60), data)
            _cache.move_to_end(key)
            while len(_cache) > _MAX_ENTRIES:
                _cache.popitem(last=False)
        job.set_result(data)
        return data
    except Exception as exc:
        job.set_exception(exc)
        raise
    finally:
        with _lock:
            _pending.pop(key, None)


def _fmp_get(path: str, apikey: str, params: str = "") -> list:
    """Quick FMP API GET, returns list or []."""
    if not apikey:
        return []
    url = f"https://financialmodelingprep.com/api/v3/{path}?apikey={quote(apikey, safe='')}{params}"
    try:
        req = Request(url, headers={"User-Agent": "ValueScope/1.0"})
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return data if isinstance(data, list) else []
    except Exception as e:
        logger.warning("Event feed unavailable (%s)", type(e).__name__)
        return []


def _group(holdings):
    groups = {"us": [], "hk": [], "ashare": [], "jp": []}
    seen = set()
    for tk, name, market in holdings:
        if tk in seen:
            continue
        seen.add(tk)
        t = {"ticker": tk, "name": name or tk}
        mk = market.upper()
        if mk in ("SHZ", "SHA", "BJ") or tk.endswith((".SZ", ".SS", ".BJ")):
            groups["ashare"].append(t)
        elif mk == "HKSE" or tk.endswith(".HK"):
            groups["hk"].append(t)
        elif tk.endswith(".T"):
            groups["jp"].append(t)
        else:
            groups["us"].append(t)
    return groups


def _news(groups, apikey, today):
    all_news = []

    # FMP news for US + HK stocks
    fmp_tickers = [t["ticker"] for t in groups["us"] + groups["hk"]]
    if fmp_tickers and apikey:
        # FMP accepts comma-separated symbols
        symbols = ",".join(fmp_tickers[:20])  # limit to 20
        items = _fmp_get("stock_news", apikey, f"&tickers={symbols}&limit=30")
        for item in items:
            all_news.append({
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "source": item.get("site", ""),
                "date": item.get("publishedDate", ""),
                "ticker": item.get("symbol", ""),
                "image": item.get("image", ""),
            })

    # A-share news via akshare
    for t in groups["ashare"][:10]:
        try:
            import akshare as ak
            code = t["ticker"].split(".")[0]
            df = ak.stock_news_em(symbol=code)
            if df is not None and not df.empty:
                for _, row in df.head(3).iterrows():
                    all_news.append({
                        "title": str(row.get("新闻标题", "")),
                        "url": str(row.get("新闻链接", "")),
                        "source": str(row.get("文章来源", "东方财富")),
                        "date": str(row.get("发布时间", "")),
                        "ticker": t["ticker"],
                        "image": "",
                    })
        except Exception as e:
            logger.warning("News unavailable (%s)", type(e).__name__)

    # Sort by date descending
    all_news.sort(key=lambda x: x.get("date", ""), reverse=True)
    return all_news[:50]


def _earnings(groups, apikey, today):
    events = []

    fmp_tickers = groups["us"] + groups["hk"] + groups["jp"]
    ticker_names = {t["ticker"]: t.get("name", t["ticker"]) for t in fmp_tickers}
    ticker_set = set(ticker_names.keys())

    if apikey and fmp_tickers:
        # Fetch calendar for a date range and filter for our tickers
        from_date = (today - timedelta(days=30)).strftime("%Y-%m-%d")
        to_date = (today + timedelta(days=90)).strftime("%Y-%m-%d")
        items = _fmp_get("earning_calendar", apikey,
                         f"&from={from_date}&to={to_date}")

        for item in items:
            sym = item.get("symbol", "")
            if sym not in ticker_set:
                continue
            eps_est = item.get("epsEstimated")
            eps_act = item.get("eps")
            status = "reported" if eps_act is not None else "upcoming"
            events.append({
                "ticker": sym,
                "name": ticker_names.get(sym, sym),
                "date": item.get("date", ""),
                "eps_estimated": eps_est,
                "eps_actual": eps_act,
                "revenue_estimated": item.get("revenueEstimated"),
                "revenue_actual": item.get("revenue"),
                "status": status,
            })

    # Sort: upcoming first (by date asc), then reported (by date desc)
    upcoming = sorted([e for e in events if e["status"] == "upcoming"],
                      key=lambda x: x["date"])
    reported = sorted([e for e in events if e["status"] == "reported"],
                      key=lambda x: x["date"], reverse=True)
    return upcoming + reported


def _ratings(groups, apikey, today):
    changes = []

    fmp_tickers = groups["us"] + groups["hk"]
    if apikey and fmp_tickers:
        cutoff = (today - timedelta(days=90)).strftime("%Y-%m-%d")

        def _fetch_grades(t):
            items = _fmp_get(f"grade/{t['ticker']}", apikey, "&limit=10")
            result = []
            for item in items:
                dt = item.get("date", "")[:10]
                if dt < cutoff:
                    continue
                prev = item.get("previousGrade") or ""
                new = item.get("newGrade") or ""
                direction = "maintain"
                # Simple upgrade/downgrade detection
                buy_words = {"buy", "overweight", "outperform", "strong buy", "positive"}
                sell_words = {"sell", "underweight", "underperform", "strong sell", "negative"}
                prev_l, new_l = prev.lower(), new.lower()
                prev_rank = 3 if any(w in prev_l for w in buy_words) else (1 if any(w in prev_l for w in sell_words) else 2)
                new_rank = 3 if any(w in new_l for w in buy_words) else (1 if any(w in new_l for w in sell_words) else 2)
                if new_rank > prev_rank:
                    direction = "upgrade"
                elif new_rank < prev_rank:
                    direction = "downgrade"

                result.append({
                    "ticker": t["ticker"],
                    "name": t.get("name", t["ticker"]),
                    "date": dt,
                    "company": item.get("gradingCompany", ""),
                    "previous": prev,
                    "new": new,
                    "direction": direction,
                })
            return result

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(_fetch_grades, t): t for t in fmp_tickers[:20]}
            for f in as_completed(futures):
                try:
                    changes.extend(f.result())
                except Exception as e:
                    logger.warning("Rating unavailable (%s)", type(e).__name__)

    changes.sort(key=lambda x: x["date"], reverse=True)
    return changes


_FEEDS = {"news": _news, "earnings": _earnings, "ratings": _ratings}
