# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""Real-time price and FX rate fetching with caching.

Extracted from portfolio-tracker/prices.py — no personal data,
all configuration via environment variables.
"""

from __future__ import annotations

import datetime
from math import isfinite
import logging
import os
import re
import time as _time
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .portfolio_db import current_path
from .portfolio_fx import acceptable, cached_rates, valid_rate

logger = logging.getLogger("valuescope.portfolio.prices")

# FMP fallback — only active when FMP_API_KEY env var is set.
# Public deployments (valuescope.app) leave this unset so user FMP keys
# are never required. Self-hosters with a subscription set it in .env.
FMP_API_KEY = os.environ.get("FMP_API_KEY", "")
FMP_BASE = "https://financialmodelingprep.com/api/v3"

# Module-level thread pool — reused across all calls (avoids create/destroy overhead)
_pool = ThreadPoolExecutor(max_workers=8)

# ── Price cache ──────────────────────────────────────────

_price_cache = {}   # {ticker: (price, currency, prev_close, ts, source)}
_PRICE_TTL = 60     # 60 seconds — fast refresh during active sessions

_fx_cache = {}      # {currency: (rate_to_cny, ts)}
_FX_TTL = 600       # 10 minutes — FX rates change slowly

_FUND_CODE_RE = re.compile(r'^\d{6}$')  # 6-digit Chinese fund codes
_fund_nav_meta: dict[str, dict] = {}
_FUND_LASTGOOD_TTL = 45 * 86400

# ── Retry config ─────────────────────────────────────────

_MAX_RETRIES = 1    # 1 retry (2 attempts total) — keep fast for 45+ positions
_RETRY_DELAY = 0.5  # seconds


def _retry(fn: Callable, retries: int = _MAX_RETRIES, delay: float = _RETRY_DELAY):
    """Call fn() with retries on exception. Returns fn() result or re-raises last exception."""
    last_exc = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as e:
            last_exc = e
            if attempt < retries:
                _time.sleep(delay * (attempt + 1))  # linear backoff: 1s, 2s
    raise last_exc


# ── FMP fallback (price + FX) ─────────────────────────────

def _fetch_fmp_quote(symbol: str) -> tuple[float, float | None]:
    """Fetch (price, previousClose) from FMP /quote. Raises on failure.

    Symbol uses yfinance suffixes (.SS, .SZ, .HK, .T) — FMP accepts them as-is
    for the markets we use. US tickers have no suffix in either source.
    """
    if not FMP_API_KEY:
        raise RuntimeError("FMP_API_KEY not set")
    import requests
    resp = requests.get(
        f"{FMP_BASE}/quote/{symbol}",
        params={"apikey": FMP_API_KEY},
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    if not data:
        raise ValueError(f"FMP returned empty for {symbol}")
    row = data[0]
    price = row.get("price")
    if price is None:
        raise ValueError(f"FMP no price for {symbol}")
    prev = row.get("previousClose")
    return float(price), (float(prev) if prev is not None else None)


# ── Eastmoney real-time quotes (A/B-shares + HKEX) ────────

_EM_QUOTE_URL = 'https://push2.eastmoney.com/api/qt/stock/get'
# f43=latest price, f59=decimal places, f60=prev close, f86=last update ts
_EM_FIELDS = 'f43,f44,f45,f46,f47,f59,f60,f86,f170'


_em_session = None


def _eastmoney_session():
    """Session for eastmoney, with retries and keep-alive disabled.

    push2.eastmoney.com closes pooled connections without responding
    (RemoteDisconnected), and urllib3 only finds out when it tries to reuse
    one — which failed far more often than opening a fresh connection each
    time. Batching means one request per refresh anyway, so there is no
    pooling benefit to trade away.
    """
    global _em_session
    if _em_session is None:
        import requests
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        sess = requests.Session()
        sess.headers.update({'User-Agent': 'Mozilla/5.0', 'Connection': 'close'})
        adapter = HTTPAdapter(max_retries=Retry(
            total=4,
            backoff_factor=0.4,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(['GET']),
        ))
        sess.mount('https://', adapter)
        _em_session = sess
    return _em_session


def _fetch_eastmoney_raw(secid: str, ticker: str) -> dict:
    """GET one quote from eastmoney push2. Returns the ``data`` dict or raises."""
    resp = _eastmoney_session().get(_EM_QUOTE_URL, params={
        'secid': secid,
        'fields': _EM_FIELDS,
        'ut': 'fa5fd1943c7b386f172d6893dbfba10b',
    }, timeout=10)
    resp.raise_for_status()
    data = resp.json().get('data', {})
    if not data:
        raise ValueError(f"No data returned for {ticker}")
    return data


def _zero_if_stale(ticker: str, f86, price: float, prev_close: float | None) -> float | None:
    """Return prev_close, or ``price`` when the quote predates today.

    A quote whose last-update date is before today in the exchange's timezone
    means there was no session today (weekend/holiday), and pairing it with
    f60 would replay the previous session's move as "today". The comparison
    must happen in the exchange's timezone, not the server's — a UTC host
    rolls the date over mid-session in Asia.
    """
    if not f86 or prev_close is None:
        return prev_close
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(_exchange_tz(ticker))
        if datetime.datetime.fromtimestamp(int(f86), tz).date() < datetime.datetime.now(tz).date():
            return price
    except (ValueError, OSError, TypeError):
        pass
    return prev_close


def _eastmoney_secid(ticker: str) -> str | None:
    """Eastmoney secid for a ticker, or None if eastmoney doesn't cover it.

    600xxx.SS -> 1.600xxx, 000xxx.SZ -> 0.000xxx, 0700.HK -> 116.00700
    """
    if not ticker or '.' not in ticker:
        return None
    code = ticker.split('.')[0]
    if not code.isdigit():
        return None
    if ticker.endswith('.SS'):
        return f'1.{code}'
    if ticker.endswith('.SZ'):
        return f'0.{code}'
    if ticker.endswith('.HK'):
        return f'116.{code.zfill(5)}'
    return None


_EM_BATCH_URL = 'https://push2.eastmoney.com/api/qt/ulist.np/get'
# f1=decimal places, f2=latest price, f12=code, f13=market,
# f18=prev close, f297=trading date (YYYYMMDD)
_EM_BATCH_FIELDS = 'f1,f2,f12,f13,f18,f297'
_EM_BATCH_SIZE = 50


def _fetch_eastmoney_batch(tickers: list[str], *, dates=None) -> dict[str, tuple[float, str, float | None]]:
    """Batch-fetch eastmoney quotes, 50 tickers per request.

    Secondary to _fetch_tencent_batch: this host drops connections often
    enough that it cannot be relied on alone (4 of 5 full-book requests
    failed while Tencent served 12 of 12), but it is a useful second opinion
    for anything Tencent does not return.

    Returns {ticker: (price, currency, prev_close)} for whatever resolved;
    tickers missing from the result are left for the per-ticker path.
    """
    by_secid = {}
    for t in tickers:
        secid = _eastmoney_secid(t)
        if secid:
            by_secid[secid] = t

    out: dict[str, tuple[float, str, float | None]] = {}
    secids = list(by_secid)
    for i in range(0, len(secids), _EM_BATCH_SIZE):
        chunk = secids[i:i + _EM_BATCH_SIZE]
        try:
            resp = _eastmoney_session().get(_EM_BATCH_URL, params={
                'secids': ','.join(chunk),
                'fields': _EM_BATCH_FIELDS,
                'ut': 'fa5fd1943c7b386f172d6893dbfba10b',
            }, timeout=15)
            resp.raise_for_status()
            diff = (resp.json().get('data') or {}).get('diff') or []
            rows = diff.values() if isinstance(diff, dict) else diff
        except Exception as e:
            logger.warning("eastmoney batch failed for %d tickers: %s", len(chunk), e)
            continue

        for row in rows:
            try:
                ticker = by_secid.get(f"{row.get('f13')}.{row.get('f12')}")
                price_raw = row.get('f2')
                if not ticker or price_raw is None or price_raw == '-':
                    continue
                # f1 carries the decimal places, so this covers HK's mixed
                # 2/3-decimal quoting and the SSE B-share x1000 scale alike.
                divisor = 10 ** int(row.get('f1') or 2)
                price = float(price_raw) / divisor
                prev_raw = row.get('f18')
                prev_close = float(prev_raw) / divisor if prev_raw not in (None, '-') else None
                if dates is not None:
                    dates[ticker] = _quote_date(row.get('f297'))
                prev_close = _zero_if_stale_date(ticker, row.get('f297'), price, prev_close)
                currency = 'HKD' if ticker.endswith('.HK') else _infer_currency(ticker)
                out[ticker] = (price, currency, prev_close)
            except (TypeError, ValueError) as e:
                logger.warning("eastmoney batch row parse failed: %s", e)

    return out


def _quote_date(raw):
    try:
        return datetime.datetime.strptime(str(raw), "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _zero_if_stale_date(ticker: str, f297, price: float, prev_close: float | None) -> float | None:
    """prev_close guard driven by eastmoney's f297 trading date (YYYYMMDD int)."""
    if not f297 or prev_close is None:
        return prev_close
    try:
        from zoneinfo import ZoneInfo
        quote_date = datetime.datetime.strptime(str(int(f297)), '%Y%m%d').date()
        if quote_date < datetime.datetime.now(ZoneInfo(_exchange_tz(ticker))).date():
            return price
    except (ValueError, OSError, TypeError):
        pass
    return prev_close


# ── Tencent real-time quotes (HKEX + SSE/SZSE, batched) ───

_TX_BATCH_URL = 'https://qt.gtimg.cn/q='
_TX_BATCH_SIZE = 60


def _tencent_symbol(ticker: str) -> str | None:
    """Tencent quote symbol for a ticker, or None if not covered.

    600415.SS -> sh600415, 002966.SZ -> sz002966, 0700.HK -> r_hk00700
    (the ``r_`` prefix is the real-time HK feed).
    """
    if not ticker or '.' not in ticker:
        return None
    code = ticker.split('.')[0]
    if not code.isdigit():
        return None
    if ticker.endswith('.SS'):
        return f'sh{code}'
    if ticker.endswith('.SZ'):
        return f'sz{code}'
    if ticker.endswith('.HK'):
        return f'r_hk{code.zfill(5)}'
    return None


def _fetch_tencent_batch(tickers: list[str], *, dates=None) -> dict[str, tuple[float, str, float | None]]:
    """Batch-fetch HKEX/SSE/SZSE quotes from Tencent. Never raises.

    Preferred over eastmoney: it answers the whole book in one request in
    ~0.5s where eastmoney dropped 4 of 5 connections at the same pace, and it
    returns prices as plain decimals — no per-market integer scale to get
    wrong, which is what made B-shares fragile on the eastmoney path.

    Returns {ticker: (price, currency, prev_close)} for whatever resolved.
    """
    by_symbol = {}
    for t in tickers:
        sym = _tencent_symbol(t)
        if sym:
            by_symbol[sym] = t

    out: dict[str, tuple[float, str, float | None]] = {}
    symbols = list(by_symbol)
    for i in range(0, len(symbols), _TX_BATCH_SIZE):
        chunk = symbols[i:i + _TX_BATCH_SIZE]
        try:
            resp = _fetch_tencent_raw(','.join(chunk))
        except Exception as e:
            logger.warning("tencent batch failed for %d tickers: %s", len(chunk), e)
            continue

        for line in resp.split('\n'):
            if '~' not in line:
                continue
            try:
                fields = line.split('~')
                # head looks like: v_r_hk00700="100
                symbol = fields[0].split('=', 1)[0].strip()[2:]
                ticker = by_symbol.get(symbol)
                if not ticker or len(fields) < 5:
                    continue
                price = float(fields[3]) if fields[3] else 0.0
                if price <= 0:
                    continue  # suspended / no quote
                prev_close = float(fields[4]) if fields[4] else None
                if prev_close is not None and prev_close <= 0:
                    prev_close = None
                # f[30] is the quote time: "2026/07/31 10:10:51" for HK,
                # "20260731101051" for the mainland boards. Reduce both to
                # YYYYMMDD for the no-session-today guard.
                digits = ''.join(c for c in (fields[30] if len(fields) > 30 else '') if c.isdigit())
                if dates is not None:
                    dates[ticker] = _quote_date(digits[:8])
                prev_close = _zero_if_stale_date(
                    ticker, digits[:8] if len(digits) >= 8 else None, price, prev_close)
                currency = 'HKD' if ticker.endswith('.HK') else _infer_currency(ticker)
                out[ticker] = (price, currency, prev_close)
            except (TypeError, ValueError, IndexError) as e:
                logger.warning("tencent batch row parse failed: %s", e)

    return out


def _fetch_tencent_raw(symbols: str) -> str:
    """GET a Tencent quote batch, decoded as GBK. Raises on failure."""
    import requests
    resp = requests.get(f'{_TX_BATCH_URL}{symbols}',
                        headers={'User-Agent': 'Mozilla/5.0'}, timeout=12)
    resp.raise_for_status()
    resp.encoding = 'gbk'
    return resp.text


# ── Xueqiu US quotes (regular + pre/post + overnight session) ──

_XQ_QUOTE_URL = 'https://stock.xueqiu.com/v5/stock/batch/quote.json'
_XQ_BOOTSTRAP_URL = 'https://xueqiu.com/hq'
_XQ_BATCH_SIZE = 40
_XQ_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
          '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')

# Reject an extended/overnight print this far off the regular close. Overnight
# books are thin and a bad tick there would flow straight into market value;
# 35% is wide enough to keep a real earnings gap (which is exactly the move
# worth seeing at 03:00 NY) and narrow enough to catch a decimal-place error.
_XQ_SANITY_BAND = 0.35

# US symbols as stored in positions: letters, optionally a class suffix
# (BRK-B). Anything with a market suffix (.HK/.T/.SS/.SZ) or a bare numeric
# fund code must not reach this feed.
_US_SYMBOL_RE = re.compile(r'^[A-Z]{1,6}([.-][A-Z])?$')

_xq_session = None
_us_session_tag: dict[str, str] = {}


def _xueqiu_us_symbol(ticker: str) -> str | None:
    """Xueqiu symbol for a US ticker, or None when this feed doesn't apply.

    AAPL -> AAPL, BRK-B -> BRK.B (Yahoo spells class shares with a dash,
    xueqiu with a dot).
    """
    tu = (ticker or '').upper()
    if not _US_SYMBOL_RE.match(tu):
        return None
    return tu.replace('-', '.')


def _xueqiu_session(force_new: bool = False):
    """Session carrying the xq_a_token cookie the quote API requires.

    The token comes from loading any xueqiu page; without it the endpoint
    answers 400016 ("please refresh"). It expires, so callers that see a
    rejected response re-bootstrap with force_new.
    """
    global _xq_session
    if _xq_session is None or force_new:
        import random
        import requests
        sess = requests.Session()
        sess.headers.update({
            'User-Agent': _XQ_UA,
            'Accept': 'application/json, text/plain, */*',
            'Referer': 'https://xueqiu.com/',
        })
        # The bootstrap page only hands out a token when it already sees a
        # device cookie, so seed one ourselves.
        sess.cookies.set('u', str(random.randint(10 ** 14, 10 ** 15)), domain='.xueqiu.com')
        sess.get(_XQ_BOOTSTRAP_URL, timeout=12)
        _xq_session = sess
    return _xq_session


def _fetch_xueqiu_raw(symbols: str) -> list[dict]:
    """GET one xueqiu quote batch. Returns the ``items`` list or raises."""
    def _get(sess):
        resp = sess.get(_XQ_QUOTE_URL, params={'symbol': symbols, 'extend': 'detail'}, timeout=12)
        return resp

    resp = _get(_xueqiu_session())
    if resp.status_code != 200 or not (resp.json().get('data') or {}).get('items'):
        # Expired token: one clean re-bootstrap, then give up to yfinance.
        resp = _get(_xueqiu_session(force_new=True))
    resp.raise_for_status()
    items = (resp.json().get('data') or {}).get('items')
    if not items:
        raise ValueError(f"xueqiu returned no items for {symbols}")
    return items


def _ny_now():
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo('America/New_York'))


def _us_day(stamp):
    # Treat 20:00–04:00 NY as a single session, including Sunday evening.
    return stamp.date() + datetime.timedelta(days=int(stamp.hour >= 20))


def _us_close_hour(day):
    """NYSE equity close for a trading date, in New York local time."""
    after_thanksgiving = day.month == 11 and day.weekday() == 4 and 23 <= day.day <= 29
    return 13 if after_thanksgiving or (day.month, day.day) in ((7, 3), (12, 24)) else 16


def _us_reference(now, stamp, reference):
    # A last price can still value holdings without being a daily return.
    if _us_day(now).weekday() >= 5:
        return None
    if stamp is None or _us_day(stamp) != _us_day(now) or stamp > now + datetime.timedelta(minutes=2):
        return None
    if (now.hour, now.minute) >= (9, 30) and now.hour < 20 and (
            stamp.date() != now.date() or (stamp.hour, stamp.minute) < (9, 30)):
        return None
    if reference and isfinite(float(reference)) and float(reference) > 0:
        return float(reference)
    return None


def _xueqiu_pick_quote(q: dict, now: datetime.datetime | None = None
                       ) -> tuple[float, float | None, str] | None:
    """Pick (price, prev_close, session) from one xueqiu US quote.

    Xueqiu carries three prices, each with its own timestamp: ``current``
    (regular session), ``current_ext`` (04:00-09:30 and 16:00-20:00 NY) and
    ``current_night_session`` (20:00-04:00 NY, the overnight book). All three stay
    populated after their window closes, so the live one is simply the one
    with the newest timestamp.

    prev_close follows the same 20:00 NY roll as _fetch_us_extended: during
    the regular and after-hours sessions the day is measured from the
    previous regular close, and from 20:00 NY onward (overnight, then
    pre-market) today's regular close becomes the reference.
    """
    from zoneinfo import ZoneInfo
    ny = ZoneInfo('America/New_York')
    now = now.astimezone(ny) if now else _ny_now()

    reg = q.get('current')
    reg = float(reg) if reg else None
    candidates = [
        ('regular', q.get('current'), q.get('timestamp')),
        ('extended', q.get('current_ext'), q.get('timestamp_ext')),
        ('night', q.get('current_night_session'), q.get('timestamp_night_session')),
    ]
    valid = [(s, float(p), int(ts)) for s, p, ts in candidates
             if p and ts and isfinite(float(p)) and float(p) > 0]
    if not valid:
        return None

    session, price, ts_ms = max(valid, key=lambda c: c[2])
    if session != 'regular' and reg and abs(price - reg) / reg > _XQ_SANITY_BAND:
        logger.warning("xueqiu %s print %.4f is %.0f%% off the regular close %.4f — ignoring",
                       session, price, abs(price - reg) / reg * 100, reg)
        if not q.get('timestamp'):
            return None
        session, price, ts_ms = 'regular', reg, int(q['timestamp'])

    when = datetime.datetime.fromtimestamp(ts_ms / 1000, ny)
    last_close = q.get('last_close')
    last_close = float(last_close) if last_close else None

    if session == 'regular':
        prev_close = last_close
    elif session == 'night':
        prev_close = reg
    else:
        # Extended print: after-hours (16:00-20:00) is still part of today's
        # session and measured from the previous close; pre-market is past
        # the roll and measured from today's close.
        prev_close = last_close if when.hour >= 16 else reg

    if _us_day(now).weekday() >= 5:
        # Scheduled weekend closure, preserve the established display convention.
        prev_close = price
    else:
        prev_close = _us_reference(now, when, prev_close)
        if session == 'night' or (session == 'extended' and when.hour < 16):
            # A pre-market / overnight mark needs the previous regular close.
            base_time = datetime.datetime.fromtimestamp(float(q.get('timestamp') or 0) / 1000, ny)
            if not 1 <= (_us_day(now) - base_time.date()).days <= 4 or base_time.hour != _us_close_hour(base_time.date()):
                prev_close = None

    return (price, prev_close, session)


def _fetch_xueqiu_us_batch(tickers: list[str], regular_only: bool = False,
                           now: datetime.datetime | None = None, *, dates=None
                           ) -> dict[str, tuple[float, str, float | None]]:
    """Batch-fetch US quotes from xueqiu. Never raises.

    Returns {ticker: (price, 'USD', prev_close)} for whatever resolved;
    anything missing is left for the yfinance path. With regular_only the
    regular-session price is returned even while an extended book is
    trading — the EOD snapshot needs a stable close, not the latest print.

    now is the clock _xueqiu_pick_quote measures the session against; it
    defaults to the real one and exists so tests can pin fixed quotes to a
    fixed wall clock.
    """
    by_symbol = {}
    for t in tickers:
        sym = _xueqiu_us_symbol(t)
        if sym:
            by_symbol[sym] = t

    out: dict[str, tuple[float, str, float | None]] = {}
    symbols = list(by_symbol)
    for i in range(0, len(symbols), _XQ_BATCH_SIZE):
        chunk = symbols[i:i + _XQ_BATCH_SIZE]
        try:
            items = _fetch_xueqiu_raw(','.join(chunk))
        except Exception as e:
            logger.warning("xueqiu batch failed for %d tickers (%s)", len(chunk), type(e).__name__)
            continue

        if not isinstance(items, list):
            continue
        for item in items:
            try:
                q = item.get('quote') or {}
                ticker = by_symbol.get((q.get('symbol') or '').upper())
                if not ticker or q.get('currency') not in (None, 'USD'):
                    continue
                if regular_only:
                    price = q.get('current')
                    if not price or float(price) <= 0:
                        continue
                    prev = q.get('last_close')
                    picked = (float(price), float(prev) if prev else None, 'regular')
                else:
                    picked = _xueqiu_pick_quote(q, now)
                if not picked:
                    continue
                price, prev_close, session = picked
                if dates is not None:
                    stamp_field = {"regular":"timestamp", "extended":"timestamp_ext", "night":"timestamp_night_session"}[session]
                    timestamp = q.get(stamp_field)
                    if timestamp:
                        at = datetime.datetime.fromtimestamp(float(timestamp) / 1000, _ny_now().tzinfo)
                        dates[ticker] = _us_day(at).isoformat()
                _us_session_tag[ticker] = session
                out[ticker] = (price, 'USD', prev_close)
            except (AttributeError, TypeError, ValueError, KeyError, OverflowError, OSError) as e:
                logger.warning("xueqiu row parse failed (%s)", type(e).__name__)

    return out


def get_price_session(ticker: str) -> str | None:
    """US trading session, or 'close' for a valuation without a live print."""
    if get_price_source(ticker) in ('sina_night', 'yahoo_night'):
        return 'night' if get_previous_close(ticker) is not None else None
    if get_price_source(ticker) == 'tencent_us_close':
        return 'close'
    if get_price_source(ticker) != 'xueqiu' or get_previous_close(ticker) is None:
        return None
    return _us_session_tag.get(ticker)


def _fetch_sina_raw(symbols: str) -> str:
    import requests
    response = requests.get('https://hq.sinajs.cn/list=' + symbols,
                            headers={'Referer': 'https://finance.sina.com.cn/'}, timeout=5)
    response.raise_for_status()
    return response.content.decode('gb18030', errors='replace')


def _sina_time(label, day, ny):
    # The feed uses English month names without a year. Resolve against
    # the expected NY date, including Sunday evening and the January roll.
    clock, zone = label.rsplit(' ', 1)
    at = datetime.datetime.strptime(f'{day.year} {clock}', '%Y %b %d %I:%M%p').replace(tzinfo=ny)
    if at.date() != day or zone != at.tzname():
        raise ValueError('Unexpected US quote day or timezone')
    return at


def _sina_night_quotes(tickers, now):
    """Only accept same-session prints with a dated regular close."""
    from .portfolio_calendar import close_day

    day = _us_day(now)
    if not tickers or 4 <= now.hour < 20 or close_day(day, 'US') != day:
        return {}
    target = close_day(day - datetime.timedelta(days=1), 'US')
    by_symbol = {'gb_' + _xueqiu_us_symbol(t).lower().replace('.', '$'): t for t in tickers}
    symbols = list(by_symbol)
    result = {}
    for i in range(0, len(symbols), _XQ_BATCH_SIZE):
        batch = symbols[i:i + _XQ_BATCH_SIZE]
        try:
            rows = _fetch_sina_raw(','.join(batch)).splitlines()
        except Exception as exc:
            logger.warning("US overnight batch unavailable (%s)", type(exc).__name__)
            continue
        for row in rows:
            key, _, body = row.partition('="')
            key = key.removeprefix('var hq_str_')
            if key not in batch:
                continue
            fields = body.removesuffix('";').split(',')
            try:
                # [1] is the regular close, [26] is one trading day older.
                regular, price = float(fields[1]), float(fields[21])
                stamp = datetime.datetime.fromtimestamp(int(fields[37]), now.tzinfo)
                night = _sina_time(fields[24], stamp.date(), now.tzinfo)
                close = _sina_time(fields[25], target, now.tzinfo)
                if (close.hour != _us_close_hour(target) or 4 <= night.hour < 20 or 4 <= stamp.hour < 20
                        or not _us_reference(now, stamp, regular) or not _us_reference(now, night, regular)
                        or not isfinite(price) or price <= 0 or abs(price / regular - 1) > _XQ_SANITY_BAND):
                    continue
                result[by_symbol[key]] = (price, 'USD', regular)
            except (IndexError, ValueError, OverflowError, OSError):
                continue
    return result


def _fetch_yahoo_night_raw(symbols: str):
    # Ticker.info omits BOATS trades. Ask for the overnight fields explicitly
    # and reuse yfinance's session for a single batched request.
    from yfinance.data import YfData
    payload = YfData().get_raw_json(
        'https://query1.finance.yahoo.com/v7/finance/quote',
        params={'symbols': symbols, 'overnightPrice': 'true', 'formatted': 'false',
                'region': 'US', 'lang': 'en-US'}, timeout=5)
    return payload['quoteResponse']['result']


def _yahoo_night_quotes(tickers, now):
    """Pair only current-session trades with the preceding US regular close."""
    from .portfolio_calendar import close_day

    day = _us_day(now)
    if not tickers or 4 <= now.hour < 20 or close_day(day, 'US') != day:
        return {}
    target = close_day(day - datetime.timedelta(days=1), 'US')
    by_symbol = {t.upper().replace('.', '-'): t for t in tickers}
    symbols = list(by_symbol)
    result = {}
    for i in range(0, len(symbols), _XQ_BATCH_SIZE):
        batch = symbols[i:i + _XQ_BATCH_SIZE]
        try:
            rows = _fetch_yahoo_night_raw(','.join(batch))
        except Exception as exc:
            logger.warning("Yahoo overnight batch unavailable (%s)", type(exc).__name__)
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if (not isinstance(row, dict) or row.get('symbol') not in batch
                    or row.get('currency') != 'USD' or row.get('marketState') != 'OVERNIGHT'):
                continue
            try:
                price = float(row['overnightMarketPrice'])
                regular = float(row['regularMarketPrice'])
                trade = datetime.datetime.fromtimestamp(float(row['overnightMarketTime']), now.tzinfo)
                close = datetime.datetime.fromtimestamp(float(row['regularMarketTime']), now.tzinfo)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue
            if (close.date() != target or close.hour != _us_close_hour(target)
                    or 4 <= trade.hour < 20
                    or not _us_reference(now, trade, regular) or not isfinite(price)
                    or price <= 0 or abs(price / regular - 1) > _XQ_SANITY_BAND):
                continue
            result[by_symbol[row['symbol']]] = (price, 'USD', regular)
    return result


def _live_us_quotes(tickers, dates):
    """Share the same live feed selection for single symbols and holdings."""
    now = _ny_now()
    night = _yahoo_night_quotes(tickers, now)
    out = {t: (quote, 'yahoo_night') for t, quote in night.items()}
    for t in night:
        dates[t] = _us_day(now).isoformat()
    remaining = [t for t in tickers if t not in night]
    if not remaining:
        return out
    primary = _fetch_xueqiu_us_batch(remaining, now=now, dates=dates)
    out.update({t: (quote, 'xueqiu') for t, quote in primary.items()})
    missing = [t for t in remaining if t not in primary or primary[t][2] is None]
    for t, quote in _sina_night_quotes(missing, now).items():
        out[t] = (quote, 'sina_night')
        dates[t] = _us_day(now).isoformat()
    for t, quote in _overnight_closes([t for t in tickers if t not in out], dates).items():
        out[t] = (quote, 'tencent_us_close')
    return out


def _overnight_closes(tickers, dates):
    """Dated regular marks for display only when the overnight feed is down."""
    from .portfolio_calendar import close_day

    now = _ny_now()
    if not tickers or 4 <= now.hour < 20:
        return {}
    target = close_day(_us_day(now) - datetime.timedelta(days=1), 'US')
    by_symbol = {'us' + _xueqiu_us_symbol(t): t for t in tickers}
    symbols = list(by_symbol)
    result = {}
    for i in range(0, len(symbols), _TX_BATCH_SIZE):
        batch = symbols[i:i + _TX_BATCH_SIZE]
        try:
            lines = _fetch_tencent_raw(','.join(batch)).splitlines()
        except Exception as exc:
            logger.warning("US close batch unavailable (%s)", type(exc).__name__)
            continue
        for line in lines:
            fields = line.split('~')
            key = fields[0].partition('=')[0].strip().removeprefix('v_')
            if key not in batch or len(fields) <= 35 or fields[35] != 'USD':
                continue
            if fields[2].rsplit('.', 1)[0] != key[2:]:
                continue
            try:
                price = float(fields[3])
                stamp = datetime.datetime.strptime(fields[30], '%Y-%m-%d %H:%M:%S')
            except ValueError:
                continue
            if not isfinite(price) or price <= 0 or stamp.date() != target or stamp.hour != _us_close_hour(target):
                continue
            ticker = by_symbol[key]
            dates[ticker] = target.isoformat()
            # Yesterday's close cannot be paired with the day before it.
            result[ticker] = (price, 'USD', None)
    return result


def prime_price_cache(tickers: list[str]) -> int:
    """Seed the price cache for every real-time-covered ticker in one shot.

    Call before fanning out per-ticker fetches; those then hit the cache
    instead of opening a connection each. Tencent answers the whole book in
    one request; eastmoney backfills anything it missed. Returns how many
    tickers were seeded.
    """
    if not tickers:
        return 0

    dates = {}
    seeded: dict[str, tuple[float, str, float | None]] = {}
    try:
        seeded = _fetch_tencent_batch(tickers, dates=dates)
    except Exception as e:
        logger.warning("tencent prime failed: %s", e)

    missing = [t for t in tickers if t not in seeded and _eastmoney_secid(t)]
    if missing:
        try:
            seeded.update(_fetch_eastmoney_batch(missing, dates=dates))
        except Exception as e:
            logger.warning("eastmoney prime failed: %s", e)

    now = _time.time()
    for ticker, (price, currency, prev_close) in seeded.items():
        if price is not None:
            _price_cache[ticker] = (price, currency, prev_close, now, 'domestic', dates.get(ticker), False)

    # US names in the same one-shot style. Snapshot callers ask for
    # regular_only, which skips the cache for US tickers, so seeding
    # extended-hours prices here cannot leak into an EOD snapshot.
    us = [t for t in tickers if t not in seeded and _xueqiu_us_symbol(t)]
    if us:
        for ticker, (quote, source) in _live_us_quotes(us, dates).items():
            _price_cache[ticker] = (*quote, _time.time(), source, dates.get(ticker), False)
            seeded[ticker] = quote

    return len(seeded)


def _fetch_ashare_domestic(ticker: str) -> tuple[float, str, float | None]:
    """Fetch SSE/SZSE price from eastmoney. Returns (price, currency, prev_close) or raises.

    Works for both A-shares (600xxx/000xxx → CNY) and B-shares (900xxx → USD,
    20xxxx → HKD). Eastmoney returns the price in the actual trading currency,
    so currency is inferred from the ticker via _infer_currency().
    """
    # Map yfinance ticker to eastmoney secid: 600xxx.SS -> 1.600xxx, 000xxx.SZ -> 0.000xxx
    code = ticker.split('.')[0]
    if ticker.endswith('.SS'):
        secid = f'1.{code}'
    elif ticker.endswith('.SZ'):
        secid = f'0.{code}'
    else:
        raise ValueError(f"Not an A-share ticker: {ticker}")

    data = _fetch_eastmoney_raw(secid, ticker)

    # Raw integer scale: A-shares & SZSE B-shares are ×100 (CNY/HKD, 2 decimals);
    # SSE B-shares are ×1000 (USD, 3 decimals — quoted in cents). Mismatching
    # this gives a 10× error on 900xxx.SS that silently inflates B-share MV.
    price_raw = data.get('f43')
    prev_raw = data.get('f60')
    if price_raw is None or price_raw == '-':
        raise ValueError(f"No price for {ticker}")

    divisor = 1000 if (_is_b_share(ticker) and ticker.endswith('.SS')) else 100
    price = float(price_raw) / divisor
    prev_close = float(prev_raw) / divisor if prev_raw and prev_raw != '-' else None
    prev_close = _zero_if_stale(ticker, data.get('f86'), price, prev_close)

    return (price, _infer_currency(ticker), prev_close)


def _fetch_domestic(ticker: str) -> tuple[float, str, float | None]:
    """Real-time quote from whichever domestic feed answers.

    Tencent first — it is the reliable one — then eastmoney. Raises when
    neither has the ticker, which drops fetch_price through to yfinance.
    """
    got = _fetch_tencent_batch([ticker])
    if ticker in got:
        return got[ticker]
    if ticker.endswith('.HK'):
        return _fetch_hk_domestic(ticker)
    return _fetch_ashare_domestic(ticker)


def _fetch_hk_domestic(ticker: str) -> tuple[float, str, float | None]:
    """Fetch HKEX price from eastmoney. Returns (price, 'HKD', prev_close) or raises.

    yfinance is NOT an equivalent source here: Yahoo's HKEX feed is
    exchange-delayed by 15 minutes (it says so itself in
    ``info['exchangeDataDelayedBy']``), which showed up as 1-3% price errors
    on active names while the session was running. Eastmoney quotes HKEX in
    real time, so it is primary and yfinance is the degraded fallback.
    """
    secid = _eastmoney_secid(ticker) if ticker.endswith('.HK') else None
    if not secid:
        raise ValueError(f"Not an HK ticker: {ticker}")

    data = _fetch_eastmoney_raw(secid, ticker)

    price_raw = data.get('f43')
    if price_raw is None or price_raw == '-':
        raise ValueError(f"No price for {ticker}")

    # Unlike the mainland boards, HKEX names are quoted at 2 or 3 decimals
    # depending on price level, so the scale must be read from f59 rather
    # than assumed — penny stocks like 1060.HK come back ×1000.
    divisor = 10 ** int(data.get('f59') or 2)
    price = float(price_raw) / divisor
    prev_raw = data.get('f60')
    prev_close = float(prev_raw) / divisor if prev_raw and prev_raw != '-' else None
    prev_close = _zero_if_stale(ticker, data.get('f86'), price, prev_close)

    return (price, 'HKD', prev_close)


def _is_b_share(ticker: str) -> bool:
    """Check if ticker is a B-share (traded in USD on SSE or HKD on SZSE)."""
    if not ticker:
        return False
    code = ticker.split('.')[0]
    # Shanghai B: 900xxx, Shenzhen B: 20xxxx (200xxx-209xxx)
    return (ticker.endswith('.SS') and code.startswith('900')) or \
           (ticker.endswith('.SZ') and code[:2] == '20' and code[2:3].isdigit())


def _infer_currency(ticker: str) -> str | None:
    """Infer trading currency from ticker suffix (best-effort)."""
    if not ticker:
        return None
    if _is_b_share(ticker):
        code = ticker.split('.')[0]
        return 'USD' if code.startswith('900') else 'HKD'  # SSE B=USD, SZSE B=HKD
    if ticker.endswith('.SS') or ticker.endswith('.SZ'):
        return 'CNY'
    if ticker.endswith('.HK'):
        return 'HKD'
    if ticker.endswith('.T'):
        return 'JPY'
    return 'USD'


def _fund_nav_pair(items: list[dict], code: str, source: str):
    """Validate a provider response and return its newest NAV pair."""
    rows = []
    for item in items:
        try:
            nav = float(item.get('DWJZ'))
            nav_date = datetime.date.fromisoformat(str(item.get('FSRQ', '')).strip())
            if nav > 0:
                rows.append((nav_date, nav))
        except (TypeError, ValueError):
            continue
    rows.sort(reverse=True)
    if not rows:
        raise ValueError(f"{source} returned no valid NAV for {code}")

    nav_date, nav = rows[0]
    prev_nav = rows[1][1] if len(rows) > 1 else None
    # Keep the provider pair intact across midnight. Daily attribution checks
    # the ledger day again at read time, including on 60-second cache hits.
    from .portfolio_calendar import book_day, previous_weekday
    if nav_date < previous_weekday(book_day()):
        prev_nav = nav

    payload = {
        'nav': nav, 'prev_nav': prev_nav, 'nav_date': nav_date.isoformat(),
        'source': source, 'saved_at': _time.time(),
    }
    _fund_nav_meta[code] = {**payload, 'stale': False}
    try:
        from backend import persistent_cache as pc
        pc.put(f"portfolio_fund_nav_lastgood:{code}", payload, ttl=_FUND_LASTGOOD_TTL)
    except Exception:
        pass
    return nav, 'CNY', prev_nav


def fetch_fund_nav(code: str) -> tuple[float | None, str | None, float | None]:
    """Fetch fund NAV. Returns (nav, 'CNY', prev_nav) or (None, None, None).

    Primary: Eastmoney's HTTPS mobile-history endpoint.  It uses a separate,
    currently reliable domain and returns the official dated unit-NAV series.
    Secondary providers are followed by a persistent last-known-good fallback;
    a transient DNS failure must never turn a fund's cost basis into its price.
    """
    # --- Primary: mobile history API (HTTPS, dated official NAVs) ---
    try:
        import requests
        resp = requests.get(
            'https://fundmobapi.eastmoney.com/FundMNewApi/FundMNHisNetList',
            params={
                'FCODE': code, 'pageIndex': 1, 'pageSize': 3,
                'deviceid': 'Wap', 'plat': 'Wap', 'product': 'EFund',
                'version': '6.2.8',
            },
            headers={'User-Agent': 'Mozilla/5.0'}, timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get('Success') is False:
            raise ValueError(data.get('ErrMsg') or 'mobile fund API failed')
        return _fund_nav_pair(data.get('Datas') or [], code, 'eastmoney_mobile')
    except Exception as e:
        logger.warning("fund NAV (eastmoney mobile) failed for %s: %s", code, e)

    # --- Primary: direct HTTP to eastmoney fund API ---
    try:
        import requests
        url = 'https://api.fund.eastmoney.com/f10/lsjz'
        resp = requests.get(url, params={
            'fundCode': code, 'pageIndex': 1, 'pageSize': 2,
        }, headers={
            'Referer': 'https://fund.eastmoney.com/',
            'User-Agent': 'Mozilla/5.0',
        }, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        items = data.get('Data', {}).get('LSJZList', [])
        if items:
            nav = items[0].get('DWJZ')
            prev_nav = float(items[1].get('DWJZ')) if len(items) > 1 and items[1].get('DWJZ') else None
            if nav:
                return _fund_nav_pair(items, code, 'eastmoney_api')
    except Exception as e:
        logger.warning("fund NAV (eastmoney direct) failed for %s: %s", code, e)

    # --- Fallback: akshare fund_open_fund_info_em ---
    try:
        import akshare as ak
        df = ak.fund_open_fund_info_em(symbol=code, indicator='单位净值走势')
        if df is not None and not df.empty and '单位净值' in df.columns:
            if '净值日期' not in df.columns:
                raise ValueError('akshare response has no NAV date')
            items = [
                {'FSRQ': str(row['净值日期']), 'DWJZ': row['单位净值']}
                for _, row in df.tail(3).iterrows()
            ]
            return _fund_nav_pair(items, code, 'akshare')
    except Exception as e:
        logger.warning("fund NAV (akshare fallback) failed for %s: %s", code, e)

    # Network/provider outages are routine.  Use the last successfully dated
    # NAV rather than silently substituting the position's cost price.
    try:
        from backend import persistent_cache as pc
        saved = pc.get(f"portfolio_fund_nav_lastgood:{code}")
        if saved and saved.get('nav') and saved.get('nav_date'):
            _fund_nav_meta[code] = {**saved, 'source': 'last_good', 'stale': True}
            return float(saved['nav']), 'CNY', float(saved['nav'])
    except Exception:
        pass
    _fund_nav_meta[code] = {'source': 'unavailable', 'nav_date': None, 'stale': True}
    return None, None, None


def _fetch_us_extended(t, currency):
    """Ticker.info can lack a current session. Keep the valuation, omit the move."""
    now = _ny_now()
    try:
        info = t.info
    except Exception:
        price = t.fast_info.last_price
        return (float(price) if price and price > 0 else None, currency, None)

    def field(prefix):
        value = info.get(prefix + 'Price')
        ts = info.get(prefix + 'Time')
        try:
            px = float(value)
            stamp = datetime.datetime.fromtimestamp(float(ts), now.tzinfo) if ts else None
            return (px if isfinite(px) and px > 0 else None, stamp)
        except (TypeError, ValueError, OverflowError, OSError):
            return None, None

    reg, at = field('regularMarket')
    value, stamp = reg, at
    reference = info.get('regularMarketPreviousClose')
    state = info.get('marketState')
    if state in ('PRE', 'PREPRE', 'POST', 'POSTPOST'):
        pre = state.startswith('PRE')
        ext, ext_time = field('preMarket' if pre else 'postMarket')
        if ext and ext_time and (not at or ext_time > at) and _us_day(ext_time) == _us_day(now):
            value, stamp = ext, ext_time
            if pre:
                reference = reg if at and 1 <= (_us_day(now) - at.date()).days <= 4 else None
            elif not at or at.date() != stamp.date():
                reference = None
    prev = _us_reference(now, stamp, reference)
    return (value, currency, prev)


_EXCHANGE_TZ_BY_SUFFIX = [
    ('.HK', 'Asia/Hong_Kong'),
    ('.T', 'Asia/Tokyo'),
    ('.SS', 'Asia/Shanghai'),
    ('.SZ', 'Asia/Shanghai'),
]


def _exchange_tz(ticker: str) -> str:
    """Exchange timezone name from the ticker suffix (no network calls)."""
    tu = (ticker or '').upper()
    if tu.isdigit():  # CN mutual funds (bare 6-digit codes)
        return 'Asia/Shanghai'
    for suffix, tz in _EXCHANGE_TZ_BY_SUFFIX:
        if tu.endswith(suffix):
            return tz
    return 'America/New_York'


def _exchange_weekend(ticker: str) -> bool:
    """True when it's Sat/Sun in the ticker's exchange timezone (suffix-based,
    no network calls — deterministic even when data sources are rate-limited)."""
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo(_exchange_tz(ticker))).weekday() >= 5


def _fetch_yfinance(ticker, currency, regular_only=False):
    """Fetch price via yfinance. Returns (price, currency, prev_close). Raises on failure."""
    import yfinance as yf
    t = yf.Ticker(ticker)

    if currency == 'USD' and not regular_only:
        return _fetch_us_extended(t, currency)
    elif currency == 'USD' and regular_only:
        try:
            info = t.info
            price = info.get('regularMarketPrice')
            prev_close = info.get('regularMarketPreviousClose')
            if price is not None:
                price = float(price)
            if prev_close is not None:
                prev_close = float(prev_close)
            return (price, currency, prev_close)
        except Exception:
            fi = t.fast_info
            price = float(fi.last_price) if fi.last_price and fi.last_price > 0 else None
            return (price, currency, None)
    else:
        fi = t.fast_info
        price = float(fi.last_price) if fi.last_price and fi.last_price > 0 else None
        # fast_info.previous_close is lightweight (no extra API call) and directly
        # gives the previous session's close — more reliable than parsing history
        prev_close = None
        try:
            pc = fi.previous_close
            if pc and pc > 0:
                prev_close = float(pc)
        except Exception:
            pass
        # Weekend in the exchange's timezone: no session today, so last_price
        # is Friday's close and previous_close is THURSDAY's — the pair would
        # show Friday's whole move as "today". Zero it instead. Timezone is
        # inferred from the ticker suffix — fi.timezone is a lazy web request
        # that gets rate-limited and would silently disable this guard.
        if prev_close is not None and _exchange_weekend(ticker):
            prev_close = price
        # Holiday guard (e.g. Japan's 海の日 falls on a Monday): the weekday
        # check can't see exchange holidays, and fast_info then pairs the last
        # session's close with the one before — showing that whole session as
        # "today". If the newest daily bar is older than today in the
        # exchange's timezone there is no session today (holiday, or simply
        # pre-open after midnight): zero the move.
        #
        # BUT a missing today-bar can also mean "session open, bar not
        # published yet" — Yahoo's daily history lags a while after the open
        # (seen on HK at 09:40). Disambiguate with live-trading evidence: on
        # a closed day the live price sits exactly on the last completed
        # bar's close; if it has moved off it, a session is running — keep
        # the move.
        elif prev_close is not None and prev_close != price:
            try:
                from zoneinfo import ZoneInfo
                hist = t.history(period='5d')
                if hist is not None and not hist.empty:
                    _bar = hist.index[-1]
                    _bar_date = _bar.date() if hasattr(_bar, 'date') else None
                    _today = datetime.datetime.now(ZoneInfo(_exchange_tz(ticker))).date()
                    _last_close = float(hist['Close'].iloc[-1])
                    _off_last_bar = (price is not None and _last_close > 0
                                     and abs(price - _last_close) / _last_close > 1e-6)
                    if _bar_date and _bar_date < _today and not _off_last_bar:
                        prev_close = price
            except Exception:
                pass  # guard is best-effort; a failed check keeps fast_info's pair
        # Fall back to history if fast_info.previous_close unavailable
        if prev_close is None:
            hist = t.history(period='5d')
            if hist is not None and not hist.empty:
                if price is None:
                    price = float(hist['Close'].iloc[-1])
                if len(hist) >= 2:
                    _bar_date = hist.index[-1].date() if hasattr(hist.index[-1], 'date') else None
                    if _bar_date and _bar_date < datetime.date.today():
                        prev_close = float(hist['Close'].iloc[-1])
                    else:
                        prev_close = float(hist['Close'].iloc[-2])
        return (price, currency, prev_close)


def _improve_us_quote(ticker, cached):
    """Try for a current reference without dropping an existing valuation."""
    price, currency, prev = _fetch_yfinance(ticker, 'USD')
    if (currency == 'USD' and price and prev and isfinite(price) and price > 0
            and isfinite(prev) and prev > 0 and _price_cache.get(ticker) is cached):
        _price_cache[ticker] = (price, currency, prev, _time.time(), 'yfinance', None, False)
        return price, currency
    return cached[:2]


def fetch_price(ticker: str, regular_only: bool = False, *,
                us_batch_attempted: bool = False) -> tuple[float | None, str | None]:
    """Fetch latest price for a ticker via yfinance (or eastmoney for funds).
    Returns (price, currency) or (None, None).
    Also caches previous_close -- access via get_previous_close(ticker).

    regular_only: if True, US stocks return regularMarketPrice (ignoring
                  pre/post-market). Used by snapshot for stable EOD values.
    """
    if not ticker:
        return None, None

    # Skip cache when regular_only (snapshot needs the regular-session price,
    # and a cached entry may hold an extended-hours one). Only US tickers have
    # an extended session, so elsewhere the cached value IS the regular price
    # and honouring the cache lets the batch prefetch serve the snapshot too.
    if not (regular_only and _eastmoney_secid(ticker) is None):
        cached = _price_cache.get(ticker)
        if cached and (_time.time() - cached[3]) < _PRICE_TTL:
            return cached[0], cached[1]

    source = None
    dates = {}
    # Chinese fund codes (6 digits, no suffix) -> use eastmoney fund API
    if _FUND_CODE_RE.match(ticker):
        nav, cur, prev_nav = fetch_fund_nav(ticker)
        result = (nav, cur, prev_nav)
        source = _fund_nav_meta.get(ticker, {}).get('source', 'fund_nav')
    else:
        currency = _infer_currency(ticker)

        # Exchanges with a real-time domestic feed, preferred over yfinance:
        #   SSE/SZSE — quoted in the actual trading currency, so B-shares work.
        #   HKEX     — yfinance is 15min delayed here (see _fetch_hk_domestic).
        # yfinance stays as the last resort when both domestic feeds are down.
        if _tencent_symbol(ticker) or _eastmoney_secid(ticker):
            try:
                result = _retry(lambda: _fetch_domestic(ticker))
                source = 'domestic'
            except Exception as e_dom:
                logger.warning("domestic API failed for %s: %s, trying yfinance...", ticker, e_dom)
                try:
                    result = _retry(lambda: _fetch_yfinance(ticker, currency, regular_only))
                    source = 'yfinance'
                except Exception as e_yf:
                    logger.warning("yfinance also failed for %s: %s", ticker, e_yf)
                    result = (None, None, None)
        else:
            us_sym = _xueqiu_us_symbol(ticker)
            result = (None, None, None)

            # The overnight batch is live-only. Never reuse it for a snapshot.
            if us_sym and not regular_only and not us_batch_attempted:
                got = _live_us_quotes([ticker], dates)
                if ticker in got:
                    result, source = got[ticker]
                    if result[2] is None and 4 <= _ny_now().hour < 20:
                        try:
                            alt = _fetch_yfinance(ticker, currency)
                            if alt[0] and alt[2]:
                                result, source = alt, 'yfinance'
                        except Exception:
                            pass

            if result[0] is None:
                try:
                    result = _retry(lambda: _fetch_yfinance(ticker, currency, regular_only))
                    source = 'yfinance'
                except Exception as e:
                    logger.warning("price fetch failed for %s: %s", ticker, e)
                    result = (None, None, None)

            # Snapshot path (regular_only): xueqiu's regular-session fields
            # back up Yahoo, which rate-limits often enough to lose an EOD.
            if result[0] is None and us_sym and regular_only:
                got = _fetch_xueqiu_us_batch([ticker], regular_only=True)
                if ticker in got:
                    result = got[ticker]
                    source = 'xueqiu'
                    logger.warning("xueqiu fallback served regular close for %s", ticker)

        # FMP fallback — last resort when yfinance/eastmoney both failed.
        # Skip B-shares: FMP returns the SS/SZ listing price in CNY, but B-shares
        # are denominated in USD/HKD, so the number would be in the wrong currency.
        if result[0] is None and FMP_API_KEY and not _is_b_share(ticker):
            try:
                price, prev = _retry(lambda: _fetch_fmp_quote(ticker))
                result = (price, currency, prev)
                source = 'fmp'
                logger.warning("FMP fallback succeeded for %s", ticker)
            except Exception as e_fmp:
                logger.warning("FMP fallback failed for %s: %s", ticker, type(e_fmp).__name__)

    # Central weekend guard — covers EVERY source (yfinance, FMP fallback,
    # eastmoney): when the exchange has no session today, price is the last
    # close and any "previous close" pairs it with the session before —
    # which would show the last trading day's move as "today". Zero it here
    # at the chokepoint so no fallback path can leak it back in.
    #
    # US trading windows can begin on Sunday 20:00 NY — still "weekend"
    # by weekday, but a live session whose move belongs to Monday.
    if (result[0] is not None and result[2] is not None
            and source != 'xueqiu' and not _FUND_CODE_RE.match(ticker) and _exchange_weekend(ticker)
            and not (_xueqiu_us_symbol(ticker) and _us_day(_ny_now()).weekday() < 5)):
        result = (result[0], result[1], result[0])

    if source == 'fmp' and _xueqiu_us_symbol(ticker) and not regular_only:
        # The fallback tuple has no exchange timestamp. Never replay yesterday.
        result = (result[0], result[1], None)

    # Only cache successful fetches; failed ones (None) should be retried immediately
    if result[0] is not None:
        meta = _fund_nav_meta.get(ticker, {}) if _FUND_CODE_RE.match(ticker) else {}
        _price_cache[ticker] = (
            result[0], result[1], result[2], _time.time(), source,
            dates.get(ticker) if source in ('xueqiu', 'sina_night', 'yahoo_night', 'tencent_us_close') else meta.get('nav_date'),
            bool(meta.get('stale', False)),
        )
    return result[0], result[1]


def last_dated_quote(ticker, currency):
    """Read one cache entry for display only. Never refresh its TTL or use it for a close."""
    cached = _price_cache.get(ticker)
    if not cached or len(cached) < 7:
        return None
    value, ccy, _, fetched, source, asof, stale = cached
    if (ccy != currency or stale or not asof or not value or not isfinite(value)
            or value <= 0 or not 0 <= _time.time() - fetched <= 72 * 3600):
        return None
    return value, source, asof


def get_previous_close(ticker: str, *, day=None) -> float | None:
    """Get cached previous close price for a ticker. Call fetch_price first."""
    cached = _price_cache.get(ticker)
    if cached:
        if _FUND_CODE_RE.match(ticker):
            from .portfolio_calendar import book_day
            try:
                nav_day = datetime.date.fromisoformat(cached[5])
            except (TypeError, ValueError, IndexError):
                return None
            day = day or book_day()
            if nav_day > day:
                return None
            if nav_day < day:
                return cached[0]  # unchanged mark until this book day's NAV arrives
        if _xueqiu_us_symbol(ticker):
            now = _ny_now()
            fetched = datetime.datetime.fromtimestamp(cached[3], now.tzinfo)
            if _us_day(now) != _us_day(fetched):
                return None
        return cached[2]  # previous_close
    return None


def get_price_source(ticker: str) -> str | None:
    """Which feed served the cached price ('domestic'/'yfinance'/'fmp'/'fund_nav')."""
    cached = _price_cache.get(ticker)
    return cached[4] if cached and len(cached) > 4 else None


def get_price_as_of(ticker: str) -> str | None:
    """Provider date where available, with NY overnight sessions rolled at 20:00."""
    cached = _price_cache.get(ticker)
    return cached[5] if cached and len(cached) > 5 else None


def is_price_stale(ticker: str) -> bool:
    """Whether the displayed quote came from a last-known-good fallback."""
    cached = _price_cache.get(ticker)
    return bool(cached[6]) if cached and len(cached) > 6 else False


# How stale a feed's quotes are, in minutes, by market. The domestic feeds
# (Tencent/eastmoney) are real time; Yahoo and FMP resell exchange-delayed
# data everywhere outside the US. Yahoo's own ``exchangeDataDelayedBy`` says
# 15 for HKEX, 15 for the mainland boards and 20 for Tokyo; measured lag was
# ~15min on all three. Mainland and HK normally come off the domestic feed
# at 0 — these numbers apply when that feed is down and we fell back, so a
# silent degradation shows up in the UI as a delay marker instead.
_DELAY_BY_SOURCE_MARKET = {
    'yfinance': {'HK': 15, 'JP': 20, 'CN': 15},
    'fmp': {'HK': 15, 'JP': 15, 'CN': 15},
}


def _market_of(ticker: str) -> str:
    tu = (ticker or '').upper()
    if tu.endswith('.HK'):
        return 'HK'
    if tu.endswith('.T'):
        return 'JP'
    if tu.endswith('.SS') or tu.endswith('.SZ'):
        return 'CN'
    return 'US'


def get_price_delay_minutes(ticker: str) -> int:
    """Quote delay in minutes for the cached price — 0 when it is real time.

    Lets the UI mark prices that cannot be trusted as "now". Japan is the
    case that actually bites: no free real-time feed covers Tokyo, so those
    quotes sit ~15-20min behind, which on an earnings day is a double-digit
    percentage move that has not shown up yet.
    """
    source = get_price_source(ticker)
    if not source:
        return 0
    return _DELAY_BY_SOURCE_MARKET.get(source, {}).get(_market_of(ticker), 0)


def fetch_fx_rate(currency: str) -> float | None:
    """Fetch FX rate to CNY. Returns rate or None."""
    if currency == 'CNY':
        return 1.0

    cached = _fx_cache.get(currency)
    if cached and (_time.time() - cached[1]) < _FX_TTL:
        return cached[0]

    def _try_yf_fx():
        import yfinance as yf
        pair = f"{currency}CNY=X"
        rate = yf.Ticker(pair).fast_info.last_price
        if rate and rate > 0:
            return float(rate)
        raise ValueError(f"Invalid FX rate for {currency}")

    try:
        result = _retry(_try_yf_fx)
    except Exception:
        result = None

    # FMP fallback (only when key set) — preferred over exchangerate.host
    if result is None and FMP_API_KEY:
        try:
            price, _ = _fetch_fmp_quote(f"{currency}CNY")
            result = price
            logger.warning("FMP FX fallback succeeded for %s", currency)
        except Exception as e_fmp:
            logger.warning("FMP FX fallback failed for %s: %s", currency, type(e_fmp).__name__)

    # Last resort: exchangerate.host (free, no key needed)
    if result is None:
        try:
            import requests
            resp = requests.get(
                'https://api.exchangerate.host/latest',
                params={'base': currency, 'symbols': 'CNY'},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            rate = data.get('rates', {}).get('CNY')
            result = float(rate) if rate else None
        except Exception:
            result = None

    # Only cache successful fetches; failed ones (None) should be retried immediately
    if not valid_rate(currency, result):
        return None
    if result is not None:
        _fx_cache[currency] = (result, _time.time())
    return result


class FxRates(dict):
    """Expose fallback currencies separately from the numeric wire format."""
    fallback = ()


def get_fx_rates(db_path: str | None = None) -> dict[str, float]:
    """Get all FX rates (from DB as fallback, then try live).

    When live rates are fetched successfully they are persisted to the
    ``fx_rates`` table so the DB fallback stays up-to-date even when
    snapshot cron cannot fetch (e.g. missing yfinance in cron env).
    """
    path = db_path or current_path()
    rates = FxRates(CNY=1.0)

    # Load DB defaults
    try:
        with sqlite3.connect(path) as conn:
            rates.update(cached_rates(conn))
    except Exception:
        pass

    # Try live rates in parallel (3 requests at once instead of sequential)
    _fx_currencies = ('USD', 'HKD', 'JPY')
    try:
        from concurrent.futures import wait
        jobs = {_pool.submit(fetch_fx_rate, c): c for c in _fx_currencies}
        done, pending = wait(jobs, timeout=15)
        for job in pending:
            job.cancel()
    except RuntimeError:
        done = ()
    _updated = []
    for job in done:
        cur = jobs[job]
        try:
            live = job.result()
        except Exception:
            continue
        if acceptable(cur, live, rates):
            rates[cur] = live
            _updated.append((cur, live))

    rates.fallback = sorted(set(rates) - {"CNY"} - {c for c, _ in _updated})
    # Persist successful live rates to DB so fallback stays fresh
    if _updated:
        try:
            with sqlite3.connect(path) as conn:
                for cur, rate in _updated:
                    conn.execute("""
                        INSERT INTO fx_rates (currency, rate_to_cny, updated_at)
                        VALUES (?, ?, datetime('now','localtime'))
                        ON CONFLICT(currency) DO UPDATE SET
                            rate_to_cny = excluded.rate_to_cny,
                            updated_at  = excluded.updated_at
                    """, (cur, rate))
                conn.commit()
        except Exception:
            pass  # best-effort; don't break the dashboard

    return rates


def refresh_all_prices(db_path: str | None = None, timeout: float = 25.0, *, tickers=None) -> dict[str, tuple[float, str]]:
    """Fetch prices for all open positions with overall timeout.
    Returns {ticker: (price, currency)}. Partial results if timeout hit."""
    from concurrent.futures import as_completed, TimeoutError as FuturesTimeoutError
    path = db_path or current_path()
    if tickers is None:
        with sqlite3.connect(path) as conn:
            tickers = [r[0] for r in conn.execute(
                "SELECT DISTINCT ticker FROM positions WHERE status='open' AND ticker != ''")]
    tickers = list(dict.fromkeys(tickers))

    results = {}
    if not tickers:
        return results

    pending = [t for t in tickers if t not in _price_cache or
               _time.time() - _price_cache[t][3] >= _PRICE_TTL]
    prime_price_cache(pending)
    attempted = set(pending)
    # A blocked worker must not hide an already-priced position. Also avoid
    # repeating the failed US batch once per stock before trying Yahoo.
    futures = {}
    for t in tickers:
        cached = _price_cache.get(t)
        if cached and _time.time() - cached[3] < _PRICE_TTL:
            results[t] = cached[:2]
            if (t in attempted and cached[2] is None and get_price_source(t) == 'xueqiu'
                    and 4 <= _ny_now().hour < 20):
                futures[_pool.submit(_improve_us_quote, t, cached)] = t
            continue
        futures[_pool.submit(fetch_price, t, us_batch_attempted=t in attempted)] = t
    try:
        for f in as_completed(futures, timeout=timeout):
            t = futures[f]
            try:
                p, c = f.result()
                if p:
                    results[t] = (p, c)
            except Exception:
                pass
    except (FuturesTimeoutError, TimeoutError):
        for job in futures:
            job.cancel()
        logger.warning("refresh_all_prices timed out after %.0fs, got %d/%d prices",
                       timeout, len(results), len(tickers))

    return results


def prefetch_all(db_path: str | None = None) -> None:
    """Prefetch FX rates and all position prices in parallel."""
    db_path = db_path or current_path()
    fx_future = _pool.submit(get_fx_rates, db_path)
    prices_future = _pool.submit(refresh_all_prices, db_path)
    fx_future.result(timeout=30)
    prices_future.result(timeout=60)
