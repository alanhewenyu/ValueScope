# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""Industry classification with multi-source fallback and SQLite caching.

Extracted from portfolio-tracker/fmp.py — genericized for any user.

Priority chain:
  1. ETF mapping (static, for known index ETFs)
  2. SQLite cache (30-day TTL)
  3. FMP API (if FMP_API_KEY is set)
  4. akshare (Chinese A/B-shares and mutual funds — free)
  5. yfinance (US, HK, JP stocks — free)

API key: set FMP_API_KEY environment variable (optional).
Cache: 30-day TTL in industry_cache table (industry rarely changes).
"""

from __future__ import annotations

import logging
import os
import time
import sqlite3
from datetime import datetime
from threading import Lock

import requests

logger = logging.getLogger("valuescope.portfolio.fmp")

from .portfolio_db import current_path

FMP_API_KEY = os.environ.get("FMP_API_KEY", "")
FMP_BASE = "https://financialmodelingprep.com/api/v3"
_CACHE_TTL = 86400 * 30  # 30 days
_MISS_TTL = 600  # avoid retrying every provider on each dashboard refresh
_pending = set()
_pending_lock = Lock()

# ETF description mapping — describes what the ETF tracks (for display)
_ETF_INDUSTRY = {
    'SPY':  ('ETF', 'S&P 500 Index'),
    'QQQ':  ('ETF', 'Nasdaq 100 Index'),
    'FXI':  ('ETF', 'China Large-Cap'),
}


# ── Cache helpers ─────────────────────────────────────────

def _ensure_table(db_path=None):
    with sqlite3.connect(db_path or current_path()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS industry_cache (
                ticker     TEXT PRIMARY KEY,
                sector     TEXT,
                industry   TEXT,
                fetched_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)


def _cache_result(ticker, sector, industry, db_path=None):
    try:
        with sqlite3.connect(db_path or current_path()) as conn:
            conn.execute("""
                INSERT INTO industry_cache (ticker, sector, industry, fetched_at)
                VALUES (?, ?, ?, datetime('now','localtime'))
                ON CONFLICT(ticker) DO UPDATE SET
                    sector     = excluded.sector,
                    industry   = excluded.industry,
                    fetched_at = excluded.fetched_at
            """, (ticker, sector, industry))
    except Exception:
        pass


# ── API fetch ─────────────────────────────────────────────

def _is_chinese_ticker(ticker: str) -> bool:
    """Check if ticker is a Chinese stock (.SS/.SZ) or mutual fund (6-digit code)."""
    if ticker.endswith('.SS') or ticker.endswith('.SZ'):
        return True
    if len(ticker) == 6 and ticker.isdigit():
        return True
    return False


def _akshare_fallback(ticker: str) -> tuple[str, str]:
    """Fetch (sector, industry) for Chinese stocks/funds via akshare (free)."""
    try:
        import akshare as ak
    except ImportError:
        return '', ''

    if ticker.endswith('.SS') or ticker.endswith('.SZ'):
        code = ticker.split('.')[0]
        try:
            df = ak.stock_individual_info_em(symbol=code)
            row = df[df['item'] == '行业']
            if not row.empty:
                industry = str(row.iloc[0]['value']).strip()
                if industry and industry != 'nan':
                    return industry, industry
        except Exception:
            pass
        return '', ''

    if len(ticker) == 6 and ticker.isdigit():
        try:
            df = ak.fund_individual_basic_info_xq(symbol=ticker)
            row = df[df['item'] == '基金类型']
            if not row.empty:
                fund_type = str(row.iloc[0]['value']).strip()
                if fund_type and fund_type != 'nan':
                    return '基金', fund_type
        except Exception:
            pass
        return '', ''

    return '', ''


def _yfinance_fallback(ticker: str) -> tuple[str, str]:
    """Free fallback: fetch (sector, industry) via yfinance."""
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info
        sector = info.get('sector', '') or ''
        industry = info.get('industry', '') or ''
        if sector in ('', 'N/A'):
            sector = ''
        if industry in ('', 'N/A'):
            industry = ''
        return sector, industry
    except Exception:
        return '', ''


def fetch_profile(ticker: str, db_path: str | None = None) -> tuple[str, str]:
    return fetch_all_industries([ticker], db_path).get(ticker, ("", ""))


def _fetch_uncached(ticker, db_path):
    if FMP_API_KEY:
        try:
            resp = requests.get(
                f"{FMP_BASE}/profile/{ticker}",
                params={"apikey": FMP_API_KEY},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if data and isinstance(data, list) and len(data) > 0:
                profile = data[0]
                is_etf = profile.get('isEtf', False)
                sector = profile.get('sector', '') or ''
                industry = profile.get('industry', '') or ''
                if is_etf or industry == 'Asset Management':
                    company_name = profile.get('companyName', '') or ''
                    sector = 'ETF'
                    industry = company_name if company_name else 'ETF'
                if sector or industry:
                    _cache_result(ticker, sector, industry, db_path)
                    return sector, industry
        except Exception as e:
            logger.warning("FMP profile fetch failed (%s)", type(e).__name__)

    if _is_chinese_ticker(ticker):
        sector, industry = _akshare_fallback(ticker)
        if sector or industry:
            _cache_result(ticker, sector, industry, db_path)
            return sector, industry

    sector, industry = _yfinance_fallback(ticker)
    if sector or industry:
        _cache_result(ticker, sector, industry, db_path)
        return sector, industry

    _cache_result(ticker, '', '', db_path)
    return '', ''


def _get_all_cached(tickers, db_path=None, *, keep_known=False):
    """Batch fetch all cached entries in a single DB query."""
    if not tickers:
        return {}
    try:
        with sqlite3.connect(db_path or current_path()) as conn:
            placeholders = ','.join('?' for _ in tickers)
            rows = conn.execute(
                f"SELECT ticker, sector, industry, fetched_at FROM industry_cache "
                f"WHERE ticker IN ({placeholders})",
                tickers,
            ).fetchall()
        results = {}
        now = datetime.now()
        for row in rows:
            if keep_known and (row[1] or row[2]):
                results[row[0]] = (row[1] or "", row[2] or "")
                continue
            try:
                fetched = datetime.strptime(row[3], '%Y-%m-%d %H:%M:%S')
            except (TypeError, ValueError):
                continue
            ttl = _CACHE_TTL if row[1] or row[2] else _MISS_TTL
            if 0 <= (now - fetched).total_seconds() < ttl:
                results[row[0]] = (row[1] or "", row[2] or "")
        return results
    except Exception:
        return {}


def _backfill(tickers, path):
    """After the response, fill only missing profiles in the originating book."""
    remaining = []
    with _pending_lock:
        for t in tickers:
            if (path, t) not in _pending:
                _pending.add((path, t))
                remaining.append(t)
    if not remaining:
        return
    try:
        fetch_all_industries(remaining, path, keep_known=True)
    finally:
        with _pending_lock:
            _pending.difference_update((path, t) for t in remaining)


def fetch_all_industries(tickers: list[str], db_path: str | None = None, *,
                         background=None, keep_known=False) -> dict[str, tuple[str, str]]:
    """Batch fetch sector/industry for a list of tickers.

    Returns {ticker: (sector, industry)}.
    Uses DB cache aggressively; only hits API for uncached tickers.
    """
    clean_tickers = list(dict.fromkeys(t for t in tickers if t))
    if not clean_tickers:
        return {}
    if background is None:
        _ensure_table(db_path)
    cached_batch = _get_all_cached(clean_tickers, db_path, keep_known=keep_known or background is not None)

    results = {}
    uncached = []

    for t in clean_tickers:
        if t in _ETF_INDUSTRY:
            results[t] = _ETF_INDUSTRY[t]
        elif t in cached_batch:
            results[t] = cached_batch[t]
        else:
            uncached.append(t)

    if background is not None and uncached:
        background.add_task(_backfill, uncached, db_path or current_path())
        return results
    for i, t in enumerate(uncached):
        sector, industry = _fetch_uncached(t, db_path)
        results[t] = (sector, industry)
        if i < len(uncached) - 1:
            time.sleep(0.22)  # ~4.5 req/sec rate limit

    return results
