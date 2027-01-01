# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""Daily portfolio snapshot — designed to run via cron.

Captures end-of-day NAV, equity, cash, leverage, and P&L for all markets.
All prices are fetched fresh. Results written to daily_snapshots table.

Usage:
    python3 -m backend.services.portfolio_snapshot              # snapshot for today
    python3 -m backend.services.portfolio_snapshot --dry-run    # print without writing

Cron (run at 06:00 Beijing time every day):
    0 6 * * * cd /path/to/valuescope && python3 -m backend.services.portfolio_snapshot >> data/snapshot.log 2>&1
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path

# Ensure project root is on path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services.portfolio_calendar import opening_day, close_day, now_cn as beijing_now
from backend.services.portfolio_fx import acceptable, cached_rates, required_rate

# Load .env
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except ImportError:
    pass

from backend.services.portfolio_db import (
    DB_PATH, get_conn, upsert_snapshot, upsert_fx, init_db, compute_capital,
    roll_units,
    mark_flows_unitized,
)
from backend.services.portfolio_prices import fetch_price, fetch_fx_rate


def _fmt(val):
    return f"{val:,.0f}" if val is not None else "—"


def _now_cn() -> datetime:
    """Beijing time — explicit so the logic also works in UTC containers."""
    return beijing_now()


def _us_closes(symbols, day):
    """Use dated regular closes only. Never read the pre/post/night fields."""
    from backend.services import portfolio_prices as prices
    from zoneinfo import ZoneInfo
    out = {}
    names = list(symbols)
    for i in range(0, len(names), prices._XQ_BATCH_SIZE):
        chunk = names[i:i + prices._XQ_BATCH_SIZE]
        try:
            items = prices._fetch_xueqiu_raw(','.join(chunk))
        except Exception as err:
            print('Snapshot US batch failed:', type(err).__name__)
            continue
        for item in items or ():
            try:
                row = item['quote']
                key = row['symbol'].upper()
                if key not in chunk or row.get('currency') not in (None, 'USD'):
                    continue
                stamp = datetime.fromtimestamp(float(row['timestamp']) / 1000,
                                               ZoneInfo('America/New_York'))
                px = float(row['current'])
                if (stamp.date() == close_day(day, symbols[key]) and stamp.hour >= 16 and
                        isfinite(px) and px > 0):
                    out[symbols[key]] = px
            except (KeyError, AttributeError, ValueError, OSError, TypeError, OverflowError):
                continue
    return out


def _closing_prices(positions, day, timeout=60, grace=15, *, dated_us=False):
    """Preserve successful results, isolate exceptions, deduplicate across brokers."""
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor, wait
    from backend.services import portfolio_prices as prices
    names = [p['ticker'] for p in positions]
    if not names:
        return []
    if len({(p["ticker"], p["currency"]) for p in positions}) != len(set(names)):
        return [None] * len(names)
    unique = list(dict.fromkeys(names))
    symbols = {}
    for p in positions:
        if p['currency'] == 'USD':
            key = prices._xueqiu_us_symbol(p['ticker'])
            if key:
                symbols[key] = p['ticker']
    try:
        resolved = _us_closes(symbols, day) if symbols else {}
    except Exception as err:
        print('Snapshot US batch unavailable:', type(err).__name__)
        resolved = {}
    domestic = [t for t in unique if t and prices._eastmoney_secid(t)]
    if domestic:
        try:
            prices.prime_price_cache(domestic)
        except Exception as err:
            print('Snapshot domestic batch failed:', type(err).__name__)
    batched = len(resolved)
    missing = [t for t in unique if t not in resolved]
    failures = Counter()
    currencies = {p["ticker"]: p["currency"] for p in positions}

    def resolve(ticker):
        target = close_day(day, ticker)
        if dated_us and ticker not in symbols.values():
            px, ccy = fetch_price(ticker, regular_only=True)
            if prices.get_price_as_of(ticker) == target.isoformat() and not prices.is_price_stale(ticker):
                return px, ccy
            if prices._FUND_CODE_RE.match(ticker) or prices._is_b_share(ticker):
                return None, None
        if dated_us:
            # Avoid an undated fast_info or extended print in the morning job.
            import yfinance as yf
            bars = yf.Ticker(ticker).history(start=target.isoformat(),
                end=(target + timedelta(days=1)).isoformat(), interval="1d",
                auto_adjust=False, actions=False, timeout=12)
            if len(bars) == 1 and bars.index[0].date() == target:
                return float(bars["Close"].iloc[0]), prices._infer_currency(ticker)
            return None, None
        return fetch_price(ticker, regular_only=True)

    if missing:
        pool = ThreadPoolExecutor(max_workers=min(len(missing), 8))
        try:
            jobs = {pool.submit(resolve, t): t for t in missing}
            done, pending = wait(jobs, timeout=timeout)
            if pending and grace:
                # Allow slow in-flight requests to finish without resubmitting them.
                late, pending = wait(pending, timeout=grace)
                done.update(late)
            for job in pending:
                job.cancel()
                failures['timeout'] += 1
            for job in done:
                try:
                    price, ccy = job.result()
                    if price is None:
                        failures['empty'] += 1
                    elif not isfinite(price) or price <= 0 or ccy != currencies[jobs[job]]:
                        failures['invalid'] += 1
                    elif not dated_us and prices.is_price_stale(jobs[job]):
                        failures['stale'] += 1
                    else:
                        resolved[jobs[job]] = price
                except Exception as exc:
                    failures[type(exc).__name__] += 1
        finally:
            pool.shutdown(wait=False)
    print(f"Quote summary: unique={len(unique)} batch={batched} valid={len(resolved)} "
          + ' '.join(f"{k}={v}" for k, v in sorted(failures.items())))
    return [resolved.get(t) for t in names]


def take_snapshot(dry_run=False, user_id: str = "local", force: bool = False):
    from backend.services import portfolio_db as db
    with db.bind_portfolio(db.current_path()):
        return _capture(_now_cn(), dry_run, user_id, force, scheduled=not force)


def _capture(now_cn, dry_run=False, user_id="local", force=False, *, replay=None, scheduled=False):
    """Fetch all prices, compute NAV, write snapshot (per user).

    force=True bypasses the Sun/Mon skip — used for the day-0 snapshot when
    a new user finishes onboarding (they should see their curve start today,
    whatever day it is; weekend prices are the weekend guard's problem)."""
    # Skip Sun/Mon — US market closed Sat/Sun, Beijing time is +1 day
    if not force and now_cn.weekday() in (6, 0):  # 6=Sun, 0=Mon
        print(f"[{now_cn:%Y-%m-%d %H:%M}] No trading day (Sun/Mon), skipping.")
        return None

    capture = now_cn.date()
    pricing = capture - timedelta(days=1)
    rollover = pricing == opening_day(pricing.year + 1)
    scheduled = not force and replay is None
    if scheduled and not 6 <= now_cn.hour < 9:
        print("Close requires the Beijing morning pricing window.")
        return None
    if replay is None and not dry_run:
        init_db()
    elif replay is not None and (force or rollover or user_id != "local" or pricing.isoformat() != "2026-12-21"):
        raise ValueError("Unsupported replay")
    if replay is not None:
        from backend.services import portfolio_db as db
        scratch = Path(replay["scratch"])
        if not scratch.is_file() or any(Path(path).exists() and scratch.samefile(path)
                for path in [db.current_path(), DB_PATH, *(p for _, p in db.PORTFOLIOS)]):
            raise ValueError("Replay requires a separate scratch database")
    ts = now_cn.strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{'='*55}")
    print(f"Portfolio Snapshot  {ts}")
    print(f"{'='*55}")

    conn = get_conn() if replay is None else get_conn(replay["scratch"])
    today = capture.isoformat()
    if conn.execute("SELECT 1 FROM daily_snapshots WHERE user_id=? AND date=?",
                    (user_id, today)).fetchone() or (force and conn.execute(
            "SELECT 1 FROM daily_snapshots WHERE user_id=?", (user_id,)).fetchone()):
        conn.close()
        return None  # onboarding only, never replace a scheduled close or stamp later flows
    if force:
        pricing = (now_cn - timedelta(hours=6)).date()
        rollover = False
    if rollover and conn.execute(
        "SELECT 1 FROM ytd_baseline_prices WHERE user_id=? AND year=? AND date>? LIMIT 1",
        (user_id, pricing.year + 1, pricing.isoformat())).fetchone():
        print("Year-end book has already changed. Reconcile before closing.")
        conn.close()
        return None
    data_version = conn.execute("PRAGMA data_version").fetchone()[0]
    if scheduled and pricing.month == 1 and pricing.day == 1:
        from backend.services.portfolio_annual import idle_opening
        held = conn.execute(
            "SELECT ticker,broker,currency,quantity FROM positions WHERE status='open' AND user_id=?",
            (user_id,)).fetchall()
        if idle_opening(conn, user_id, pricing, held):
            conn.close()
            # A completed no-op still runs the scheduled backup. Leave the
            # previous close as the latest actual observation.
            print("New Year holiday. No new valuation. Backup only.")
            return {"skipped": "opening_holiday"}
    # Official snapshots never freeze a fallback rate. Do not persist placeholders.
    fx = {"CNY": 1.0}
    cached = cached_rates(conn) if replay is None else {}
    for cur in ("USD", "HKD", "JPY"):
        rate = fetch_fx_rate(cur) if replay is None else replay["fx"].get(cur)
        if acceptable(cur, rate, cached):
            fx[cur] = rate

    # ── Positions ──
    positions = conn.execute("""
        SELECT ticker, name, market, broker, currency, quantity, cost_price
        FROM positions WHERE status='open' AND user_id=?
    """, (user_id,)).fetchall()

    equity_mv = 0.0
    total_cost_cny = 0.0
    total_pnl_cny = 0.0
    market_mv = {}
    market_pnl = {}

    if any(p["currency"] not in fx for p in positions):
        print("ABORT: required live FX unavailable.")
        conn.close()
        return None
    if replay is not None:
        _fetched = [replay["closes"].get((row["ticker"], row["currency"])) for row in positions]
    else:
        _fetched = _closing_prices(positions, pricing, dated_us=scheduled)
    if scheduled:
        end = _now_cn()
        cutoff = 8 if any(row["currency"] == "JPY" for row in positions) else 9
        if end.date() != capture or not 6 <= end.hour < cutoff:
            print("ABORT: outside morning quote window.")
            conn.close()
            return None
    stale_count = sum(px is None or not isfinite(px) or px <= 0 for px in _fetched)
    print(f"Positions: {len(positions)} ({stale_count} stale prices)")
    if stale_count:
        print(f"ABORT: {stale_count}/{len(positions)} prices stale — Snapshot NOT saved.")
        conn.close()
        return None

    for i, pos in enumerate(positions):
        ticker, name, market, broker, currency, qty, cost_price = (
            pos["ticker"], pos["name"], pos["market"], pos["broker"],
            pos["currency"], pos["quantity"], pos["cost_price"],
        )
        rate = fx[currency]

        price = _fetched[i]
        mv_cny = qty * price * rate
        cost_cny = qty * cost_price * rate
        pnl_cny = mv_cny - cost_cny

        equity_mv += mv_cny
        total_cost_cny += cost_cny
        total_pnl_cny += pnl_cny
        market_mv[market] = market_mv.get(market, 0) + mv_cny
        market_pnl[market] = market_pnl.get(market, 0) + pnl_cny

    print(f"Equity MV:  ¥{_fmt(equity_mv)}")

    # Recheck under the write lock. A second worker must not consume
    # new flows after somebody else won the day's INSERT OR IGNORE.
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute("PRAGMA data_version").fetchone()[0] != data_version:
        # Shared quote/FX tables may change independently. Compare book rows.
        current = conn.execute("SELECT ticker,name,market,broker,currency,quantity,cost_price "
                               "FROM positions WHERE status='open' AND user_id=?", (user_id,)).fetchall()
        if current != positions:
            conn.close()
            return None
    if not force and replay is None:
        end = pricing.isoformat()
        # Recheck all irreversible changes under the same lock as the insert.
        # Includes edits, full closes (no remaining position), Flex and CSV writes.
        if any(conn.execute("SELECT 1 FROM " + table + " WHERE user_id=? AND " + condition + " LIMIT 1",
                            (user_id, end)).fetchone() for table, condition in (
                ("portfolio_activity", "posted_on>?"),
                ("closed_trades", "close_date>?"),
                ("positions", "date(created_at)>?"),
                ("positions", "date(updated_at,'utc','+2 hours')>?"),
                ("margin_balances", "date(updated_at,'utc','+2 hours')>?"),
                ("ytd_baseline_prices", "date>?"))):
            print("ABORT: ledger changed after pricing cutoff.")
            conn.close()
            return None
    if scheduled:
        end_time = _now_cn()
        if end_time.date() != capture or not 6 <= end_time.hour < cutoff:
            conn.close()
            return None
    if conn.execute("SELECT 1 FROM daily_snapshots WHERE user_id=? AND date>=?", (user_id, today)).fetchone():
        conn.close()
        return None
    if force and conn.execute("SELECT 1 FROM daily_snapshots WHERE user_id=?", (user_id,)).fetchone():
        conn.close()
        return None
    for table, col in (("cash_balances","balance"), ("margin_balances","amount")):
        if any(r[0] not in fx for r in conn.execute(
                f"SELECT currency FROM {table} WHERE user_id=? AND {col}<>0", (user_id,))):
            print("ABORT: missing or invalid FX.")
            conn.close()
            return None
    for cur, rate in fx.items():
        if cur != 'CNY' and not dry_run:
            upsert_fx(conn, cur, rate)
    # ── Cash (IBKR-style: negative balance = margin loan) ──
    pos_cash = 0.0
    neg_cash = 0.0  # margin loans expressed as negative cash
    cash_ccy: dict[str, float] = {}  # signed CNY exposure by currency
    balances = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT account,currency,balance FROM cash_balances WHERE user_id=?", (user_id,))}
    after_close = 0.0
    if not force:
        # A Jan 1 deposit entered between the close and the job is not
        # part of Dec 31 cash. It stays pending for the next unit roll.
        for broker, cur, amount, cny, linked in conn.execute(
                "SELECT broker,currency,amount,amount_cny,cash_linked FROM deposit_history "
                "WHERE user_id=? AND unitized_on IS NULL AND deposit_date>?",
                (user_id, pricing.isoformat())):
            if not linked or amount is None or cur not in fx or (broker, cur) not in balances:
                conn.close()
                return None  # cannot reconstruct an unlinked cash correction
            balances[broker, cur] = balances.get((broker, cur), 0) - amount
            after_close += cny
    for (_, currency), balance in balances.items():
        if not balance:
            continue
        v = balance * required_rate(fx, currency)
        cash_ccy[currency] = cash_ccy.get(currency, 0.0) + v
        if v >= 0:
            pos_cash += v
        else:
            neg_cash += -v
    cash_cny = pos_cash
    print(f"Cash:       ¥{_fmt(pos_cash)}" + (f"  (margin via negative cash: ¥{_fmt(neg_cash)})" if neg_cash else ""))

    # ── Leverage: legacy in_house rows + negative cash + off-exchange ──
    in_house = 0.0
    off_exchange = 0.0
    for row in conn.execute("SELECT category, currency, amount FROM margin_balances WHERE user_id=?", (user_id,)):
        if not row["amount"]:
            continue
        rate = required_rate(fx, row["currency"])
        amt_cny = row["amount"] * rate
        # Liability denominated in a currency = negative exposure to it
        cash_ccy[row["currency"]] = cash_ccy.get(row["currency"], 0.0) - amt_cny
        if row["category"] == "in_house":
            in_house += amt_cny
        elif row["category"] == "off_exchange":
            off_exchange += amt_cny
    total_leverage = in_house + neg_cash + off_exchange
    print(f"Leverage:   ¥{_fmt(total_leverage)} (in={_fmt(in_house)}, neg_cash={_fmt(neg_cash)}, off={_fmt(off_exchange)})")

    # ── Metrics ──
    total_assets = equity_mv + cash_cny
    net_assets = total_assets - total_leverage
    pnl_pct = (total_pnl_cny / total_cost_cny * 100) if total_cost_cny > 0 else 0

    print(f"\nTotal Assets: ¥{_fmt(total_assets)}")
    print(f"Net Assets:   ¥{_fmt(net_assets)}")
    print(f"Unrealized:   ¥{_fmt(total_pnl_cny)} ({pnl_pct:+.1f}%)")

    # ── Capital ──
    capital = compute_capital(conn, fx, user_id=user_id) - after_close
    print(f"Capital:      ¥{_fmt(capital)}")

    # ── Write snapshot ──
    flow_end = pricing.isoformat()
    market_json = json.dumps(market_mv, ensure_ascii=False)
    print(f"Market MV:    {market_json}")

    # ── TWR unitization. Inception seeds unit_nav at NAV/Capital so the
    #    series continues the legacy performance curve without a seam ──
    unit_res = roll_units(conn, user_id, today, net_assets, capital=capital, flow_end=flow_end)
    units, unit_nav = unit_res if unit_res else (None, None)
    if unit_nav is not None:
        print(f"Unit NAV:     {unit_nav:.4f}  ({units:,.0f} units)")

    if dry_run:
        print(f"\n[DRY RUN] Would write snapshot for {today}")
    else:
        market_pnl_json = json.dumps(market_pnl, ensure_ascii=False)
        realized = conn.execute(
            "SELECT SUM(realized_pnl_cny),COUNT(*),COUNT(realized_pnl_cny) FROM closed_trades "
            "WHERE user_id=? AND (close_date IS NULL OR close_date<=?)", (user_id, flow_end)).fetchone()
        realized_cny = (realized[0] or 0) if realized[1] == realized[2] else None
        inserted = upsert_snapshot(conn, today, total_assets, net_assets,
                        equity_mv, cash_cny, total_leverage, total_pnl_cny,
                        market_data=market_json, capital=capital,
                        market_pnl=market_pnl_json, user_id=user_id, realized_pnl_cny=realized_cny,
                        units=units, unit_nav=unit_nav,
                        fx_json=json.dumps(fx),
                        cash_json=json.dumps(cash_ccy, ensure_ascii=False),
                        priced_on=pricing.isoformat())
        if not inserted:
            conn.close()
            return None

        # Flows are only "spent" once the snapshot that priced them exists
        if units is not None:
            n_flows = mark_flows_unitized(conn, user_id, today, flow_end=flow_end)
            if n_flows:
                print(f"Flows rolled: {n_flows}")

        if rollover and positions:
            from backend.services.portfolio_db import record_ytd_baselines
            rows = {(p["ticker"], p["broker"]): (price, p["currency"], p["quantity"], p["cost_price"])
                    for p, price in zip(positions, _fetched)}
            record_ytd_baselines(conn, pricing.year + 1, rows, pricing.isoformat(), user_id=user_id)

        conn.commit()
        print(f"\n✓ Snapshot saved for {today}")

    conn.close()

    return {
        "date": today,
        "total_assets": total_assets,
        "net_assets": net_assets,
        "equity_mv": equity_mv,
        "cash_cny": cash_cny,
        "leverage": total_leverage,
        "pnl": total_pnl_cny,
    }


def backup_db(keep_daily=7, *, paths=None):
    """Publish dated and latest backups independently of the snapshot transaction."""
    from backend.services.portfolio_backup import backup_books
    from backend.services.portfolio_db import PORTFOLIOS

    configured = os.environ.get("BACKUP_DIR", "").strip()
    folder = Path(configured).expanduser() if configured else Path(DB_PATH).parent / "backups"
    if paths is None:
        paths = [p for _, p in PORTFOLIOS] or [DB_PATH]
    sources = list(dict.fromkeys(Path(p) for p in paths))
    return backup_books(sources, folder, _now_cn().date(), keep_daily)


def _wait_for_retry(seconds):
    """Recheck wall time after a wake instead of sleeping the remaining interval."""
    import time
    deadline = _now_cn() + timedelta(seconds=seconds)
    remaining = seconds
    while remaining > 0:
        step = min(10, remaining)
        time.sleep(step)
        remaining = min(remaining - step, (deadline - _now_cn()).total_seconds())


def _already_captured(path, day):
    from contextlib import closing
    try:
        uri = Path(path).absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as c:
            return bool(c.execute("SELECT 1 FROM daily_snapshots WHERE user_id='local' AND date=?",
                                  (day.isoformat(),)).fetchone())
    except sqlite3.Error:
        return False


def run_morning(paths, *, sleep=None):
    """Retry only unfinished books. A late wake must never reprice yesterday."""
    from contextlib import closing
    from backend.services import portfolio_db as db
    sleep = sleep or _wait_for_retry
    start = _now_cn()
    if start.weekday() in (6, 0) or start.hour < 6:
        print("Skipping outside scheduled close window.")
        return None
    if start.hour >= 9:
        complete = all(_already_captured(p, start.date()) for p in paths)
        print("Close window passed. Backup only.", "Complete." if complete else "Missing close.")
        return complete
    pending = list(dict.fromkeys(paths))
    expired = 0
    for delay in (0, 20, 60, 180, 300, 600, 600):
        now = _now_cn()
        if not pending or now.date() != start.date() or now.hour >= 9:
            break
        if delay:
            if (now + timedelta(seconds=delay)).hour >= 9:
                break
            print(f"Retrying {len(pending)} unfinished book(s) in {delay}s.", flush=True)
            sleep(delay)
        for path in pending.copy():
            now = _now_cn()
            if now.date() != start.date() or not 6 <= now.hour < 9:
                break
            try:
                if not Path(path).is_file():
                    print("ABORT: missing ledger. No empty database created.")
                    continue
                with db.bind_portfolio(path):
                    db.init_db()
                    with closing(db.get_conn()) as c:
                        if c.execute("SELECT 1 FROM daily_snapshots WHERE user_id='local' AND date=?",
                                     (start.date().isoformat(),)).fetchone():
                            pending.remove(path)
                            continue
                        if now.hour >= 8 and c.execute("SELECT 1 FROM positions WHERE user_id='local' "
                                "AND status='open' AND currency='JPY'").fetchone():
                            pending.remove(path)
                            expired += 1
                            continue
                    if _capture(now, scheduled=True):
                        pending.remove(path)
            except Exception as exc:
                print("Snapshot failed:", type(exc).__name__, flush=True)
    if pending or expired:
        print(f"ABORT: {len(pending) + expired} book(s) incomplete after scheduled attempts.")
    return not pending and not expired


def run_scheduled(paths):
    """Preserve the exit signal for either an incomplete close or a failed backup."""
    paths = tuple(paths)
    captured = run_morning(paths)
    if captured is None:
        return 0
    backed_up = backup_db(paths=paths)
    return 0 if captured and backed_up else 1


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    from backend.services.portfolio_db import PORTFOLIOS, bind_portfolio
    paths = [path for _, path in PORTFOLIOS] or [DB_PATH]
    if dry:
        for path in paths:
            with bind_portfolio(path):
                take_snapshot(dry_run=True)
    else:
        # The local launchd job may start during a brief maintenance wake.
        # Hold idle sleep only for this process, without changing power settings.
        if sys.platform == "darwin" and 6 <= _now_cn().hour < 9:
            import subprocess
            try:
                subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
            except OSError:
                print("Idle sleep protection unavailable.", flush=True)
        sys.exit(run_scheduled(paths))
