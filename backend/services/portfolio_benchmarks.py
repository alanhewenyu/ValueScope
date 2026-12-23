"""CNY benchmark series and the FX attribution of official portfolio closes."""
import logging
import threading
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from backend.services.portfolio_calendar import book_day, close_day, opening_day
from backend.services.portfolio_fx import BOUNDS

logger = logging.getLogger(__name__)

# Serialize upstream downloads and recheck the cache after taking the lock.
_BENCH_FETCH_LOCK = threading.Lock()

# How stale a backfilled benchmark series may be before it is dropped instead
# of drawn. Long enough to ride out a bad weekend, short enough that a frozen
# feed shows up as a missing line rather than a silently wrong comparison.
_LASTGOOD_MAX_AGE_DAYS = 5
_US_INDICES = {"Nasdaq 100": "^NDX", "S&P 500": "^GSPC"}
_NY = ZoneInfo("America/New_York")


def _us_target():
    # Match the last settled NAV day, never the live chart estimate.
    return close_day(book_day() - timedelta(days=1), 'US')


def _regular_index_close(yf, symbol, target):
    """Yahoo can publish a final regular price before the daily bar appears."""
    try:
        meta = yf.Ticker(symbol).history_metadata
        if (meta.get("symbol") != symbol or meta.get("currency") != "USD"
                or meta.get("instrumentType") != "INDEX"):
            return None
        at = datetime.fromtimestamp(meta["regularMarketTime"], _NY)
        price = float(meta["regularMarketPrice"])
        if at.date() == target and 16 <= at.hour < 20 and isfinite(price) and price > 0:
            return price
    except Exception as exc:
        logger.warning("No confirmed close for %s (%s)", symbol, type(exc).__name__)
    return None


def _covers_day(rows, day):
    return any(r["date"] == day for r in reversed(rows or []))


def _tencent_csi_closes(start, end):
    """CSI 300 daily closes. Tencent can return bars before the requested start."""
    import math
    import pandas as pd
    import requests

    first, stop = pd.Timestamp(start), pd.Timestamp(end)
    closes = {}
    for year in range(first.year, stop.year + 1):
        lo = max(first, pd.Timestamp(year=year, month=1, day=1))
        hi = min(stop - pd.Timedelta(days=1), pd.Timestamp(year=year, month=12, day=31))
        if lo > hi:
            continue
        response = requests.get(
            "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
            params={"param": f"sh000300,day,{lo.date()},{hi.date()},640,qfq"},
            timeout=(3, 7),
        )
        response.raise_for_status()
        history = response.json()["data"]["sh000300"]["day"]
        for row in history:
            date = row[0]
            if lo.date().isoformat() <= date <= hi.date().isoformat():
                close = float(row[2])  # date, open, close, high, low
                if math.isfinite(close) and close > 0:
                    closes[pd.Timestamp(date)] = close
    return pd.Series(closes, dtype=float).sort_index()


def _csi_covers_start(rows, start):
    # A single recent quote sometimes arrives for a multi-month request.
    return (len(rows) >= 2 and rows[0]["date"] <= start < rows[-1]["date"])


def get_benchmarks(start: str = "2024-01-01"):
    """Benchmark series in CNY terms: {name: [{date, close}, ...]}.

    Correctness measures (each one fixed an observed distortion):
    - closes selected by explicit (Close, ticker) label — concurrent
      yfinance downloads can return another symbol's data (see _FX_SANE)
    - S&P 500 / Hang Seng converted to CNY — the portfolio TWR is
      CNY-denominated; a USD-terms index hides the FX component (~1.7pp
      YTD 2026) and overstates the alternative
    - CSI 300 requires a usable starting level and later history; try
      399300.SZ and then the 510300 ETF when the primary feed falls short
      (rebased returns are what the chart uses, so the proxy is fine)
    - the fetch window starts 10 days before `start` so the frontend can
      rebase at the last close on/before the portfolio's first snapshot
      (snapshots exist on Saturdays; indices don't)
    - cache complete responses for ten minutes and partial results for two
    """
    try:
        import yfinance as yf
        import pandas as pd
    except ImportError:
        return {}
    import bisect
    import datetime as _dt
    from backend import persistent_cache as pc

    cache_key = f"benchmarks_cny:{start}"

    def usable_cached():
        entry = pc.get_with_age(cache_key)
        if entry is None:
            return None
        cached, age = entry
        # A previously complete cache can become partial at the Beijing roll.
        if age >= 120 and any(not _covers_day(cached.get(k), _us_target().isoformat())
                              for k in _US_INDICES):
            return None
        if cached is not None and "CSI 300" in cached and not _csi_covers_start(cached["CSI 300"], start):
            return None
        return cached

    cached = usable_cached()
    if cached is not None:
        return cached

    with _BENCH_FETCH_LOCK:
        cached = usable_cached()
        if cached is not None:
            return cached
        return _fetch_benchmarks(start, cache_key, yf, pd, bisect, _dt, pc)


def _fetch_benchmarks(start, cache_key, yf, pd, bisect, _dt, pc):
    """The uncached body of /benchmarks. Called under _BENCH_FETCH_LOCK."""
    import time as _time

    fetch_start = (_dt.date.fromisoformat(start) - _dt.timedelta(days=10)).isoformat()
    end = (pd.Timestamp.now() + pd.DateOffset(days=1)).strftime("%Y-%m-%d")
    target = _us_target()
    target_date = target.isoformat()

    def dl(ticker: str):
        hist = yf.download(ticker, start=fetch_start, end=end,
                           progress=False, auto_adjust=True)
        if hist is None or hist.empty:
            return None
        close = (hist[("Close", ticker)] if isinstance(hist.columns, pd.MultiIndex)
                 else hist["Close"]).dropna()
        close = close[close.map(lambda value: isfinite(value) and value > 0)].sort_index()
        return close if not close.empty else None

    expected = (("CSI 300", "000300.SS", "CNY"),
                ("S&P 500", "^GSPC", "USD"),
                ("Nasdaq 100", "^NDX", "USD"),
                ("Hang Seng", "^HSI", "HKD"))
    series: dict[str, tuple] = {}  # name -> (close_series, ccy)
    for name, ticker, ccy in expected:
        for _attempt in range(3):  # Yahoo flakes transiently, and throttles
            if _attempt:
                _time.sleep(0.5 * _attempt)  # back off — an immediate retry
                # runs straight back into the same rate limit
            try:
                s = dl(ticker)
                if s is not None:
                    series[name] = (s, ccy)
                    break
                logger.warning("benchmark %s (%s): empty frame from Yahoo "
                               "(attempt %d)", name, ticker, _attempt + 1)
            except Exception as e:
                logger.warning("benchmark %s (%s) fetch failed (attempt %d): %s: %s",
                               name, ticker, _attempt + 1, type(e).__name__, e)

    # Repair only the matching index, before currency conversion and before
    # considering ETF proxies. Never append an index level to an ETF series.
    for name, symbol in _US_INDICES.items():
        if name not in series:
            continue
        prices, _ = series[name]
        if target in prices.index.date or prices.index[0].date().isoformat() > start:
            continue
        price = _regular_index_close(yf, symbol, target)
        if price is not None:
            prices = prices.copy()
            prices.loc[pd.Timestamp(target, tz=prices.index.tz)] = price
            series[name] = (prices.sort_index(), "USD")

    # ETF proxy fallback for the US indices (same idea as 510300 for CSI300:
    # the chart uses rebased returns, so a tracking ETF is fine)
    for name, proxy in (("Nasdaq 100", "QQQ"), ("S&P 500", "SPY")):
        if name not in series:
            try:
                s = dl(proxy)
                if s is not None:
                    logger.info("benchmark %s served from %s proxy", name, proxy)
                    series[name] = (s, "USD")
            except Exception as e:
                logger.warning("benchmark %s proxy %s failed: %s: %s",
                               name, proxy, type(e).__name__, e)

    # Check both ends of the requested window. A current quote without
    # history cannot be rebased. Prefer an independent index feed before
    # another Yahoo symbol or the ETF proxy; never splice their levels.
    latest = max((s.index[-1].date() for s, _ in series.values()), default=None)
    primary = series.pop("CSI 300", None)
    best = None
    candidate = primary[0] if primary else None
    for ticker in ("000300.SS", "Tencent sh000300", "399300.SZ", "510300.SS"):
        try:
            if ticker == "Tencent sh000300":
                candidate = _tencent_csi_closes(fetch_start, end)
            elif ticker != "000300.SS":
                candidate = dl(ticker)
            if candidate is None or len(candidate) < 2:
                continue
            first, last = candidate.index[0].date(), candidate.index[-1].date()
            if not first.isoformat() <= start < last.isoformat():
                continue
            if best is None or last > best.index[-1].date():
                best = candidate
            if latest is None or (latest - last).days <= 4:
                break
        except Exception as exc:
            logger.warning("CSI 300 history from %s failed: %s", ticker, exc)
    if best is not None:
        series["CSI 300"] = (best, "CNY")

    results: dict[str, list] = {}
    # Both US indices use the same conversion series.
    rates_by_currency = {}
    for name, (s, ccy) in series.items():
        if ccy not in rates_by_currency:
            rates = _fx_history(ccy, fetch_start) if ccy != "CNY" else []
            rates_by_currency[ccy] = ([r[0] for r in rates], [r[1] for r in rates])
        rd, rv = rates_by_currency[ccy]
        rows = []
        for ts, close in zip(s.index, s):
            d = pd.to_datetime(ts).strftime("%Y-%m-%d")
            v = float(close)
            if ccy != "CNY":
                if not rd:
                    rows = []
                    break  # no sane FX series — drop rather than mislead
                i = bisect.bisect_right(rd, d) - 1
                if i < 0:
                    continue
                v *= rv[i]
            rows.append({"date": d, "close": v})
        if rows:
            results[name] = rows
    lastgood_key = f"benchmarks_cny_lastgood:{start}"
    prev = dict(pc.get(lastgood_key) or {})
    if results or prev:
        # A series that failed every fetch would otherwise vanish from the
        # chart for the whole cache TTL — backfill it from the last complete
        # response, and keep partial results cached only briefly so the gap
        # heals on the next request instead of an hour later.
        if "CSI 300" in prev and not _csi_covers_start(prev["CSI 300"], start):
            del prev["CSI 300"]
        # A nonempty but shorter download must not replace a better window.
        # Keep the whole prior series, not individual CNY or proxy prices.
        cutoff = (book_day() - timedelta(days=_LASTGOOD_MAX_AGE_DAYS)).isoformat()
        for name in _US_INDICES:
            old, new = prev.get(name), results.get(name)
            if not old or not new or old[0]["date"] > start or old[-1]["date"] < cutoff:
                continue
            if (new[0]["date"] > start or old[-1]["date"] > new[-1]["date"]
                    or (_covers_day(old, target_date) and not _covers_day(new, target_date))):
                del results[name]
        # Freshness is judged on what we actually fetched. Counting backfilled
        # series as "complete" made the response look healthy, cached it for
        # the full TTL and re-armed lastgood's 7-day TTL with the same stale
        # copy — a ratchet that kept the chart on an old date indefinitely.
        complete = (all(name in results for name, _, _ in expected)
                    and all(_covers_day(results[k], target_date) for k in _US_INDICES))
        # Only refresh lastgood with what we fetched ourselves; never write a
        # backfilled series back, or its age becomes unknowable.
        if results:
            pc.put(lastgood_key, {**prev, **results}, ttl=7 * 86400)
        for name, _, _ in expected:
            if name in results or name not in prev or not prev[name]:
                continue
            stale_to = prev[name][-1]["date"]
            if stale_to < cutoff:
                # Past this age the copy stops being a gap-filler and becomes
                # a wrong answer: the frontend truncates the portfolio side to
                # the benchmark's last close, so a frozen index silently
                # freezes the whole comparison. Drop the line instead.
                logger.error("benchmark %s dropped — lastgood too stale (last close %s)",
                             name, stale_to)
                continue
            results[name] = prev[name]
            logger.warning("benchmark %s served from lastgood, last close %s",
                           name, stale_to)
        # 10 min, not 1h: the hero/perf charts now show a live intraday
        # portfolio point, so a stale benchmark would skew beating/trailing
        pc.put(cache_key, results, ttl=600 if complete else 120)
    return results


_MARKET_CCY = {"A股": "CNY", "基金": "CNY", "B股": "HKD", "港股": "HKD",
               "日股": "JPY", "美股": "USD"}


# Plausible {ccy}CNY bounds. Concurrent yfinance downloads (snapshot price
# fetches racing fx-impact) have been observed returning another symbol's
# data — e.g. the USDCNY series filled with a JP stock price — which then
# poisons the 6h cache and blows up fx-impact by orders of magnitude.
# Reject the whole series if any close falls outside the band.
_FX_SANE = BOUNDS


def _fx_history(ccy: str, start: str) -> list[tuple[str, float]]:
    """Daily {ccy}CNY closes since start, sorted asc. Cached 6h; [] on failure."""
    from backend import persistent_cache as _pc
    key = f"fxhist:{ccy}:{start}"
    lo, hi = _FX_SANE.get(ccy, (0.0, float("inf")))
    cached = _pc.get(key)
    if cached is not None:
        if all(lo <= c <= hi for _, c in cached):
            return cached
        # poisoned pre-validation cache entry — drop and refetch
        _pc.delete(key)
    rows: list[tuple[str, float]] = []
    try:
        import yfinance as yf
        import pandas as pd
        end = (pd.Timestamp.now() + pd.DateOffset(days=1)).strftime("%Y-%m-%d")
        hist = yf.download(f"{ccy}CNY=X", start=start, end=end,
                           progress=False, auto_adjust=True)
        if hist is not None and not hist.empty:
            if isinstance(hist.columns, pd.MultiIndex):
                # select by explicit ticker label so a response carrying a
                # different symbol's columns raises instead of slipping through
                close = hist[("Close", f"{ccy}CNY=X")]
            else:
                close = hist["Close"]
            close = close.dropna()
            rows = [(pd.to_datetime(d).strftime("%Y-%m-%d"), float(c))
                    for d, c in zip(close.index, close)]
    except Exception:
        rows = []
    if rows and not all(lo <= c <= hi for _, c in rows):
        logger.warning("fx history %sCNY rejected: values out of sane range "
                       "[%s, %s] (yfinance cross-talk?)", ccy, lo, hi)
        rows = []
    if rows:
        _pc.put(key, rows, ttl=6 * 3600)
    return rows


def get_fx_impact(path: str, user_id: str):
    """YTD FX contribution to the CNY-denominated TWR.

    Per snapshot interval: fx return = sum of prev-day currency weights
    (equity MVs from market_data over net_assets) x FX moves; chained
    geometrically. Local (currency-hedged) return is the residual
    (1+total)/(1+fx)-1. Signed cash and margin are included
    when the snapshot contains per-currency cash exposure.
    """
    import datetime as _dt
    import bisect
    import json as _j
    from backend.services.portfolio_db import get_conn
    jan1 = opening_day(book_day().year).isoformat()
    with get_conn(path) as conn:
        snaps = conn.execute(
            "SELECT COALESCE(priced_on,date(date,'-1 day')), net_assets, capital, unit_nav, market_data, cash_json "
            "FROM daily_snapshots WHERE user_id=? AND COALESCE(priced_on,date(date,'-1 day'))>=? "
            "AND net_assets IS NOT NULL ORDER BY date ASC",
            (user_id, jan1)).fetchall()
    # A scheduled close supersedes onboarding for the same pricing day.
    by_date = {row[0]: row for row in snaps}
    series = []
    for date, na, cap, unav, md, cj in by_date.values():
        val = unav if (unav is not None and unav > 0) else (
            na / cap if cap and cap > 0 and na is not None else None)
        if val is not None and na and na > 0:
            series.append((date, val, na, md, cj))
    if len(series) < 2:
        return {}

    fx_start = (_dt.date.fromisoformat(series[0][0]) - _dt.timedelta(days=10)).isoformat()
    hist: dict[str, tuple[list[str], list[float]]] = {}

    def rate_on(ccy: str, date: str) -> float | None:
        if ccy == "CNY":
            return 1.0
        if ccy not in BOUNDS:
            return None
        if ccy not in hist:
            rows = _fx_history(ccy, fx_start)
            hist[ccy] = ([r[0] for r in rows], [r[1] for r in rows])
        h = hist[ccy]
        i = bisect.bisect_right(h[0], date) - 1
        return h[1][i] if i >= 0 else None

    def ccy_weights(md_raw, cash_raw, date: str, net_assets: float) -> dict[str, float] | None:
        if not md_raw:
            return None
        try:
            md = _j.loads(md_raw)
        except Exception:
            return None
        out: dict[str, float] = {}
        for mkt, v in md.items():
            ccy = _MARKET_CCY.get(mkt, "USD")
            if isinstance(v, dict):
                # legacy nested {ccy: native MV} format (2026-03 early rows)
                for c, native in v.items():
                    r = rate_on(c, date)
                    if r is None or not isinstance(native, (int, float)):
                        return None
                    out[c] = out.get(c, 0.0) + native * r
            elif isinstance(v, (int, float)):
                out[ccy] = out.get(ccy, 0.0) + v
        # Signed per-currency cash/liability exposure (recorded since
        # 2026-07); folds margin loans in — exact from that date onward
        if cash_raw:
            try:
                for c, v in _j.loads(cash_raw).items():
                    if isinstance(v, (int, float)):
                        out[c] = out.get(c, 0.0) + v
            except Exception:
                pass
        return {c: mv / net_assets for c, mv in out.items()}

    tot_f = fx_f = 1.0
    covered = 0
    for i in range(1, len(series)):
        d0, v0, na0, md0, cj0 = series[i - 1]
        d1, v1 = series[i][0], series[i][1]
        tot_f *= v1 / v0
        w = ccy_weights(md0, cj0, d0, na0)
        if w is None:
            continue
        r_fx = 0.0
        ok = True
        for ccy, wt in w.items():
            if ccy == "CNY" or not wt:
                continue
            r0, r1 = rate_on(ccy, d0), rate_on(ccy, d1)
            if not r0 or not r1:
                ok = False
                break
            r_fx += wt * (r1 / r0 - 1)
        if ok:
            fx_f *= 1 + r_fx
            covered += 1
    if covered != len(series) - 1:
        return {}
    return {
        "total_pct": round((tot_f - 1) * 100, 2),
        "fx_pp": round((fx_f - 1) * 100, 2),
        "local_pct": round((tot_f / fx_f - 1) * 100, 2),
        "start": series[0][0],
        "end": series[-1][0],
    }
