# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""IBKR Flex Web Service sync — fetch, parse, reconcile against tracker.

Enabled when IBKR_FLEX_TOKEN + IBKR_FLEX_QUERY_ID are set (backend/.env).
The token is read-only (report access, no trading). Flex is EOD data: at
Beijing mornings the newest statement is the *previous* trade date — the
intended cadence is an evening pull (statement lands ~14:00-20:00 Beijing)
so positions are reconciled before the next US session opens.
"""
from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
import json
from backend.services import portfolio_db as db, portfolio_daily
from backend.services.portfolio_calendar import book_day, previous_weekday
from backend.services.portfolio_fx import valid_rate
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from threading import Lock
import urllib.request
import urllib.error
import urllib.parse
import ssl
import socket
import xml.etree.ElementTree as ET

logger = logging.getLogger("valuescope.ibkr_flex")

_BASE = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService"
_CACHE_KEY = "ibkr_flex_stmt"
_CACHE_TTL = 1800  # report is EOD; 30min is plenty
_LASTGOOD_KEY = "ibkr_flex_stmt_lastgood"
_LASTGOOD_TTL = 3 * 86400  # fallback when IBKR's gateway is in its
                           # maintenance window — the statement is EOD, so
                           # yesterday evening's pull is still the newest
                           # data that exists until the next US close
_COOLDOWN_KEY = "ibkr_flex_cooldown"
_COOLDOWN_TTL = 900  # after a failure, back off — hammering during IBKR's
                     # maintenance windows escalates 1001 into a 1025 lockout

# Match tolerances: broker rounding on diluted/average cost displays
_QTY_TOL = 1e-4
_COST_ABS_TOL = 0.05
_COST_REL_TOL = 0.001
_CASH_TOL = 0.01


def enabled() -> bool:
    return bool(os.getenv("IBKR_FLEX_TOKEN") and os.getenv("IBKR_FLEX_QUERY_ID"))


def map_ticker(symbol: str, exchange: str | None, currency: str | None) -> str:
    """IBKR symbol → tracker ticker convention."""
    sym = (symbol or "").strip()
    exch = (exchange or "").upper()
    if exch == "SEHK" or (currency == "HKD" and sym.isdigit()):
        return sym.zfill(4) + ".HK"
    if exch in ("TSEJ", "TSE.JPN") or currency == "JPY":
        # some statements already carry the .T suffix in the symbol
        return sym if sym.upper().endswith(".T") else sym + ".T"
    return sym


def _last_good(pc) -> dict | None:
    """Most recent successful statement, marked stale for the caller."""
    lg = pc.get(_LASTGOOD_KEY)
    if lg and lg.get("accounts"):
        return {**lg, "stale": True}
    return None


_reason = ContextVar("flex_failure", default="unavailable")
_fetch_lock = Lock()


def last_failure() -> str:
    return _reason.get()


def failure_details() -> dict:
    """Read the existing backoff without extending it or exposing API responses."""
    from backend import persistent_cache as pc
    reason = last_failure()
    result = {"unavailable": True, "reason": reason}
    if reason in ("account_map", "switched", "unavailable"):
        return result
    entry = pc.get_with_age(_COOLDOWN_KEY)
    if not entry:
        return result
    cached, age = entry
    if reason != "cooldown" and cached != reason:
        return result
    if reason == "cooldown" and isinstance(cached, str) and re.fullmatch(
        r"(?:(?:send_|report_)?(?:http_[0-9]{3}|network|dns|timeout|certificate|tls|refused|reset)"
        r"|flex_[0-9]{3,5}|send_failed|not_ready|empty_report|invalid_report|fetch_error)", cached
    ):
        result["previous_reason"] = cached
    if 0 <= age < _COOLDOWN_TTL:
        result["retry_at"] = math.ceil(time.time() + _COOLDOWN_TTL - age)
    return result


def _fail(pc, reason):
    _reason.set(reason)
    logger.warning("IBKR Flex failure (%s)", reason)
    pc.put(_COOLDOWN_KEY, reason, ttl=_COOLDOWN_TTL)
    return _last_good(pc)


def _error_tag(text):
    m = re.search(r"<ErrorCode>\s*([0-9]{3,5})\s*</ErrorCode>", text)
    return "flex_" + m[1] if m else None


def fetch_statement(force: bool = False) -> dict | None:
    # Prevent simultaneous navigation / Strict Mode mounts from starting
    # duplicate Flex jobs. The second caller rechecks the cache under lock.
    with _fetch_lock:
        return _fetch_locked(force)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _flex_opener():
    context = ssl.create_default_context()
    if not context.get_ca_certs() and not os.getenv("SSL_CERT_FILE") and not os.getenv("SSL_CERT_DIR"):
        try:
            import certifi
            context.load_verify_locations(cafile=certifi.where())
        except (ImportError, OSError):
            pass
    return urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=context))


def _request_flex(opener, action, token, qid, timeout):
    params = urllib.parse.urlencode({"t": token, "q": qid, "v": 3})
    req = urllib.request.Request(f"{_BASE}/{action}?{params}", headers={"User-Agent": "ValueScope/5.3"})
    with opener.open(req, timeout=timeout) as result:
        return result.read().decode("utf-8-sig")


def _connection_issue(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"http_{exc.code}"
    cause = getattr(exc, "reason", exc)
    for kind, tag in ((ssl.SSLCertVerificationError, "certificate"), (ssl.SSLError, "tls"),
                      (socket.gaierror, "dns"), (TimeoutError, "timeout"),
                      (ConnectionRefusedError, "refused"), (ConnectionResetError, "reset")):
        if isinstance(cause, kind):
            return tag
    return "network"


def _fetch_locked(force: bool = False) -> dict | None:
    """Two-step Flex pull. Returns parsed dict or None (disabled/failure).

    On gateway failure (IBKR's nightly maintenance window regularly rejects
    or drops requests during Beijing daytime) falls back to the last
    successful statement with stale=True — an EOD report doesn't get any
    fresher by retrying, and a review-only recon against yesterday's close
    beats silently showing nothing.
    """
    _reason.set("unavailable")
    if not enabled():
        return None
    from backend import persistent_cache as pc
    if not force:
        cached = pc.get(_CACHE_KEY)
        if cached and cached.get("accounts"):
            return cached
        cooldown = pc.get(_COOLDOWN_KEY)
        if cooldown is not None:
            _reason.set("cooldown")
            return _last_good(pc)

    tok = os.getenv("IBKR_FLEX_TOKEN")
    qid = os.getenv("IBKR_FLEX_QUERY_ID")
    phase = "send"
    try:
        opener = _flex_opener()
        r1 = _request_flex(opener, "SendRequest", tok, qid, timeout=30)
        m = re.search(r"<ReferenceCode>(\d+)</ReferenceCode>", r1)
        if not m:
            # 1001 = generation window/throttle, 1025 = lockout from retries.
            # Single attempt + cooldown; the next page load after TTL retries.
            return _fail(pc, _error_tag(r1) or "send_failed")
        ref = m.group(1)
        phase = "report"
        xml = None
        for _ in range(6):
            time.sleep(4)
            body = _request_flex(opener, "GetStatement", tok, ref, timeout=30)
            if "<FlexQueryResponse" in body:
                xml = body
                break
        if xml is None:
            return _fail(pc, _error_tag(body) or "not_ready")
        data = _parse(xml)
        if not data.get("accounts"):
            return _fail(pc, "empty_report")
    except (ET.ParseError, ValueError):
        return _fail(pc, "invalid_report")
    except OSError as exc:
        return _fail(pc, phase + "_" + _connection_issue(exc))
    except Exception:
        return _fail(pc, "fetch_error")
    if data:
        from datetime import datetime
        data["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        data["stale"] = False
        pc.put(_CACHE_KEY, data, ttl=_CACHE_TTL)
        pc.delete(_COOLDOWN_KEY)
        pc.put(_LASTGOOD_KEY, data, ttl=_LASTGOOD_TTL)
    return data


def _parse(xml: str) -> dict:
    """One FlexStatement node per account — the query may span several."""
    root = ET.fromstring(xml)
    accounts: dict[str, dict] = {}
    for stmt in root.findall(".//FlexStatement"):
        acct = stmt.get("accountId") or "?"
        if acct in accounts or acct == "?":
            raise ValueError("Invalid Flex account")
        if any(row.get("accountId") not in (None, "", acct)
               for row in stmt.iter() if row.tag in {"Trade", "OpenPosition", "CashTransaction", "CashReportCurrency"}):
            raise ValueError("Mixed Flex accounts")
        positions = []
        for p in stmt.findall(".//OpenPosition"):
            try:
                # Both fields are statement averages and can be identical.
                # Neither independently verifies the AVG displayed by TWS.
                open_px = p.get("openPrice")
                tax_basis = float(p.get("costBasisPrice") or 0)
                positions.append({
                    "ticker": map_ticker(p.get("symbol"), p.get("listingExchange"), p.get("currency")),
                    "symbol": p.get("symbol"),
                    "name": p.get("description") or p.get("symbol"),
                    "currency": p.get("currency"),
                    "quantity": float(p.get("position") or 0),
                    "cost_price": float(open_px) if open_px not in (None, "") else tax_basis,
                    "tax_basis": tax_basis,
                    "mark_price": float(p.get("markPrice") or 0),
                })
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid Flex position") from exc
        cash = {}
        for c in stmt.findall(".//CashReportCurrency"):
            ccy = c.get("currency")
            try:
                if ccy and ccy != "BASE_SUMMARY":
                    if ccy in cash:
                        raise ValueError("Ambiguous cash balance")
                    cash[ccy] = float(c.get("endingCash"))
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid Flex cash") from exc
        # Trade executions (stocks only — FX conversions etc. excluded):
        # these let reconcile-apply book sells with real fill prices.
        # NB: the Trades section carries no assetCategory attribute, so FX
        # conversions are recognised by their CCY.CCY symbol instead.
        trades = []
        for t in stmt.findall(".//Trade"):
            if (t.get("assetCategory") or "STK") != "STK":
                continue
            if re.fullmatch(r"[A-Z]{3}\.[A-Z]{3}", t.get("symbol") or ""):
                continue  # currency pair (e.g. USD.JPY) — an FX conversion
            try:
                d = t.get("tradeDate") or ""
                if len(d) == 8 and d.isdigit():
                    d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                trades.append({
                    "ticker": map_ticker(t.get("symbol"), t.get("listingExchange") or t.get("exchange"), t.get("currency")),
                    "quantity": float(t.get("quantity") or 0),  # signed: sells < 0
                    "price": float(t.get("tradePrice") or 0),
                    "fee": -float(t.get("ibCommission") or 0),
                    "fee_currency": t.get("ibCommissionCurrency") or t.get("currency"),
                    "date": d,
                    "currency": t.get("currency"),
                })
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid Flex execution") from exc
        # Cash transactions (present once the query's CashTransactions
        # section is enabled): dividends / withholding tax / interest —
        # feeds the per-position dividend ledger
        cash_txs = []
        for ct in stmt.findall(".//CashTransaction"):
            typ = ct.get("type") or ""
            if typ not in ("Dividends", "Payment In Lieu Of Dividends",
                           "Withholding Tax", "Broker Interest Paid",
                           "Broker Interest Received"):
                continue
            try:
                stamp = ct.get("settleDate") or ct.get("dateTime") or ct.get("reportDate") or ""
                d = _iso(stamp[:8] if stamp[:8].isdigit() else stamp[:10])
                sym = ct.get("symbol") or ""
                cash_txs.append({
                    "ticker": map_ticker(sym, ct.get("listingExchange"), ct.get("currency")) if sym else None,
                    "type": typ,
                    "currency": ct.get("currency"),
                    "amount": float(ct.get("amount") or 0),
                    "date": d,
                    "description": ct.get("description") or "",
                })
            except (TypeError, ValueError):
                continue
        accounts[acct] = {
            "report_date": _iso(stmt.get("toDate")),
            "positions": positions,
            "cash": cash,
            "trades": trades,
            "cash_transactions": cash_txs,
            "trade_count": len(trades),
            "account": acct,
        }
    return {"accounts": accounts}


def _account_map() -> dict[str, str]:
    """Configured portfolio name to Flex account mapping."""
    raw = os.getenv("IBKR_FLEX_MAP", "")
    out = {}
    for part in raw.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip() in out or not k.strip() or not v.strip() or v.strip() in out.values():
                return {}
            out[k.strip()] = v.strip()
    return out


def _active_portfolio_name() -> str | None:
    for name, path in db.PORTFOLIOS:
        if os.path.realpath(path) == os.path.realpath(db.current_path()):
            return name
    return None


def _pick_statement(fetched: dict | None, conn=None) -> dict | None:
    accounts = (fetched or {}).get("accounts") or {}
    if not accounts:
        return None
    if conn is not None and db.PORTFOLIOS:
        with db.bind_portfolio(db.connection_path(conn)):
            name = _active_portfolio_name()
    else:
        name = _active_portfolio_name()
    if os.getenv("IBKR_FLEX_MAP", "").strip() or len(db.PORTFOLIOS) > 1:
        key = _account_map().get(name)
    else:
        key = next(iter(accounts)) if len(accounts) == 1 else None
    stmt = accounts.get(key)
    if not key or key == "?" or not stmt or stmt.get("account") != key:
        return None
    return stmt


def _iso(value):
    try:
        if len(value) == 8 and value.isdigit():
            value = datetime.strptime(value, "%Y%m%d").date().isoformat()
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        return ""


def _statement_status(fetched, stmt):
    """An older IBKR close can be the latest successful pull during Beijing daytime."""
    if fetched.get("stale") or stmt.get("stale"):
        return "fallback"
    today = book_day()
    report = _iso(stmt.get("report_date"))
    if not report or report > today.isoformat():
        return "invalid_date"
    if report[:4] != str(today.year):
        # A fresh Flex pull can span the New Year holiday. Require a matching
        # preview revision even for Dec 31 and never auto-post on preview.
        if (today - date.fromisoformat(report)).days <= 7:
            return "earlier"
        return "prior_year"
    return "earlier" if report < previous_weekday(today).isoformat() else "current"


def _matches_preview(recon, revision):
    """Earlier closes require an explicit selection against the exact displayed values."""
    if not recon or recon["stale"]:
        return False
    if revision is None:
        return recon["statement_status"] == "current"
    return revision == recon["revision"]


def _revision(stmt, rows, cash):
    payload = [stmt, sorted(map(tuple, rows)), sorted(map(tuple, cash))]
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _safe_fills(trades, report, currency):
    return all(_iso(t.get("date")) == report and t.get("currency") == currency
               and math.isfinite(t["quantity"]) and t["quantity"] != 0
               and math.isfinite(t["price"]) and t["price"] > 0
               and math.isfinite(t.get("fee", 0))
               and (not t.get("fee") or t.get("fee_currency", currency) == currency)
               for t in trades)


def _record_fills(conn, user, broker, ticker, market, trades):
    for t in trades:
        portfolio_daily.record(conn, user, broker, ticker, market, t["currency"],
                               t["quantity"], t["price"], t.get("fee", 0), t["date"])


def _ensure_dividend_table(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dividend_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            account TEXT,
            ticker TEXT,
            type TEXT NOT NULL,
            currency TEXT,
            amount REAL NOT NULL,
            date TEXT,
            description TEXT,
            source TEXT DEFAULT 'ibkr_flex',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE(user_id, account, date, ticker, type, amount, description)
        )""")


def _sync_cash_transactions(conn, stmt: dict, user_id: str) -> int:
    """Append broker-reported dividends/tax/interest into the ledger.

    Fact feed, not a user decision: rows are append-only and deduped on the
    full natural key, so re-pulling the same statement is idempotent. The
    ledger is what makes per-position *total* return (incl. dividends)
    computable long-term — cost basis stays untouched by design.
    """
    txs = stmt.get("cash_transactions") or []
    if not txs:
        return 0
    _ensure_dividend_table(conn)
    n = 0
    for t in txs:
        if (not _iso(t.get("date")) or t["date"] > _iso(stmt.get("report_date"))
                or not t.get("currency") or not math.isfinite(t["amount"])):
            continue
        # NULLs are pairwise-distinct in SQLite UNIQUE constraints — store
        # empty strings so the dedupe key actually dedupes
        cur = conn.execute(
            "INSERT OR IGNORE INTO dividend_log "
            "(user_id, account, ticker, type, currency, amount, date, description) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (user_id, stmt.get("account") or "", t["ticker"] or "", t["type"],
             t["currency"] or "", t["amount"], t["date"] or "", t["description"] or ""))
        n += cur.rowcount
    return n


def _ensure_ignore_table(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ibkr_recon_ignores (
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            ticker TEXT NOT NULL,
            tracker_val REAL,
            ibkr_val REAL,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (user_id, kind, ticker)
        )""")


def _val_matches(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= max(1e-6, abs(b) * 1e-6)


def _buy_check(stmt, tk, tp, fp, ambiguous, stale):
    """Preview the same fills that Apply will use. Do not infer an average from tax lots."""
    gap = fp["quantity"] - tp["quantity"]
    trades = [t for t in stmt.get("trades", []) if t["ticker"] == tk]
    buys = [t for t in trades if t["quantity"] > 0 and t["price"] > 0]
    covered = sum(t["quantity"] for t in buys)
    detail = {"gap": gap, "covered": covered, "count": len(buys),
              "broker": tp["broker"], "currency": tp["currency"], "cost": tp["cost_price"]}
    if ambiguous:
        detail["block"] = "ambiguous_accounts"
    elif stale:
        detail["block"] = "cached_statement"
    elif tp["currency"] != fp.get("currency") or any(
            t.get("currency") and t["currency"] != tp["currency"] for t in buys):
        detail["block"] = "currency_mismatch"
    elif len(trades) != len(buys) or not _safe_fills(buys, _iso(stmt["report_date"]), tp["currency"]):
        detail["block"] = "invalid_fills"
    elif abs(covered - gap) > _QTY_TOL:
        detail["block"] = "no_trade_details"
    else:
        spend = sum(t["quantity"] * t["price"] + t.get("fee", 0) for t in buys)
        detail["new_cost"] = (tp["quantity"] * (tp["cost_price"] or 0) + spend) / fp["quantity"]
    return detail


def _matching_brokers(conn, user_id, broker_prefix, stmt):
    brokers = {r[0] for r in conn.execute(
        "SELECT broker FROM positions WHERE user_id=? AND broker LIKE ? UNION "
        "SELECT account FROM cash_balances WHERE user_id=? AND account LIKE ?",
        (user_id, broker_prefix + "%", user_id, broker_prefix + "%"))}
    if len(brokers) > 1 or any(re.fullmatch(r"U[0-9]+", b[len(broker_prefix):]) and
                               b[len(broker_prefix):] != stmt["account"] for b in brokers):
        return None
    return brokers


def reconcile(conn, user_id: str = "local", broker_prefix: str = "盈透", *, _source=None) -> dict | None:
    """Diff the connection’s mapped Flex statement against its holdings and cash.

    Multi-account: picks the statement mapped to the active portfolio via
    IBKR_FLEX_MAP, even for a single-account response.

    Known intentional differences (e.g. transfer-in positions keeping the
    original pre-transfer cost while IBKR carries a different basis) can be
    whitelisted via ignore_diffs(); an ignore is pinned to BOTH sides'
    values, so if either side moves the diff resurfaces.

    One write does happen here: broker-reported cash transactions
    (dividends/tax/interest) are appended to dividend_log — a deduped
    fact feed, not a bookkeeping decision.
    """
    fetched = fetch_statement() if _source is None else _source
    stmt = _pick_statement(fetched, conn)
    if stmt is None:
        if fetched and fetched.get("accounts"):
            _reason.set("account_map")
        elif fetched:
            _reason.set("empty_report")
        return None
    if (any(not math.isfinite(v) for v in stmt["cash"].values()) or
            any(not p.get("ticker") or not p.get("currency") or not math.isfinite(p["quantity"]) or
                not math.isfinite(p["cost_price"]) for p in stmt["positions"])):
        _reason.set("invalid_report")
        return None
    if _matching_brokers(conn, user_id, broker_prefix, stmt) is None:
        _reason.set("account_map")
        return None
    status = _statement_status(fetched, stmt)
    stale = status not in ("current", "earlier")
    if status == "current" and _source is None:
        _sync_cash_transactions(conn, stmt, user_id)

    rows = conn.execute(
        "SELECT ticker, quantity, cost_price, broker, currency FROM positions "
        "WHERE user_id=? AND broker LIKE ? AND quantity > 0",
        (user_id, broker_prefix + "%")).fetchall()
    from collections import Counter
    tracker_counts = Counter(r[0] for r in rows)
    flex_counts = Counter(p["ticker"] for p in stmt["positions"])
    tracker = {r[0]: {"quantity": r[1], "cost_price": r[2], "broker": r[3], "currency": r[4]} for r in rows}
    flex = {p["ticker"]: p for p in stmt["positions"]}

    diffs = []
    cost_notes = []
    for tk, fp in flex.items():
        tp = tracker.get(tk)
        if tp is None:
            diffs.append({"kind": "missing_tracker", "ticker": tk,
                          "ibkr": fp["quantity"], "tracker": None,
                          "note": f"盈透持有 {fp['quantity']:g} 股，tracker 无此持仓"})
            continue
        if abs(fp["quantity"] - tp["quantity"]) > _QTY_TOL:
            diffs.append({"kind": "qty", "ticker": tk,
                          "ibkr": fp["quantity"], "tracker": tp["quantity"],
                          "note": "数量不一致"})
            if fp["quantity"] > tp["quantity"]:
                diffs[-1]["buy_check"] = _buy_check(stmt, tk, tp, fp,
                    tracker_counts[tk] != 1 or flex_counts[tk] != 1, stale)
        # A standalone basis change requires a separate decision, after the
        # share count matches. Show the exact value the user would be adopting.
        c0, c1 = tp["cost_price"] or 0, fp["cost_price"] or 0
        if abs(c1 - c0) > max(_COST_ABS_TOL, abs(c0) * _COST_REL_TOL):
            cost_notes.append({"kind": "cost", "ticker": tk,
                               "ibkr": c1, "tracker": c0, "currency": fp["currency"],
                               "can_confirm_cost": (not stale and c1 > 0 and tp["currency"] == fp["currency"]
                                                    and tracker_counts[tk] == flex_counts[tk] == 1
                                                    and abs(fp["quantity"] - tp["quantity"]) <= _QTY_TOL),
                               "note": "Flex 成本可能与持仓平均成本口径不同"})
    for tk, tp in tracker.items():
        if tk not in flex:
            diffs.append({"kind": "missing_ibkr", "ticker": tk,
                          "ibkr": None, "tracker": tp["quantity"],
                          "note": f"tracker 记有 {tp['quantity']:g} 股，盈透报表无此持仓"})

    cash_rows = conn.execute(
        "SELECT currency, SUM(balance) FROM cash_balances "
        "WHERE user_id=? AND account LIKE ? GROUP BY currency",
        (user_id, broker_prefix + "%")).fetchall()
    tracker_cash = {r[0]: r[1] or 0 for r in cash_rows}
    for ccy, amt in stmt["cash"].items():
        t = tracker_cash.get(ccy, 0)
        if abs(amt - t) > _CASH_TOL:
            diffs.append({"kind": "cash", "ticker": ccy,
                          "ibkr": round(amt, 2), "tracker": round(t, 2),
                          "note": f"{ccy} 现金余额不一致（差 {amt - t:+,.2f}）"})

    # Previewing an earlier report must not create tables or post cash transactions.
    ignores = {}
    if not stale and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ibkr_recon_ignores'").fetchone():
        ignores = {(r["kind"], r["ticker"]): (r["tracker_val"], r["ibkr_val"])
                   for r in conn.execute(
                       "SELECT kind, ticker, tracker_val, ibkr_val "
                       "FROM ibkr_recon_ignores WHERE user_id=?", (user_id,))}
    visible = []
    ignored = 0
    for d in diffs:
        ig = ignores.get((d["kind"], d["ticker"]))
        if ig and _val_matches(d.get("tracker"), ig[0]) and _val_matches(d.get("ibkr"), ig[1]):
            ignored += 1
        else:
            visible.append(d)

    return {
        "report_date": stmt["report_date"],
        "account": stmt["account"],
        "checked_positions": len(flex),
        "trade_count": stmt["trade_count"],
        "diffs": visible,
        "cost_notes": cost_notes,
        "ignored": ignored,
        "stale": stale,
        "statement_status": status,
        "revision": _revision(stmt, rows, cash_rows),
        "fetched_at": fetched.get("fetched_at"),
    }


def ignore_diffs(conn, items: list[dict], user_id: str = "local",
                 broker_prefix: str = "盈透", *, revision=None) -> dict:
    """Whitelist selected current diffs — pinned to today's values on both
    sides so any future movement re-surfaces them."""
    fetched = fetch_statement()
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    recon = reconcile(conn, user_id, broker_prefix, _source=fetched) if fetched else None
    if not _matches_preview(recon, revision):
        reason = "stale_diff" if recon and not recon["stale"] else "no_statement"
        return {"ignored": [], "skipped": [{**it, "reason": reason} for it in items]}
    current = {(d["kind"], d["ticker"]): d for d in recon["diffs"]}
    _ensure_ignore_table(conn)
    done, skipped = [], []
    for it in items:
        d = current.get((it.get("kind"), it.get("ticker")))
        if d is None:
            skipped.append({**it, "reason": "not_in_current_diffs"})
            continue
        conn.execute(
            "INSERT OR REPLACE INTO ibkr_recon_ignores "
            "(user_id, kind, ticker, tracker_val, ibkr_val) VALUES (?,?,?,?,?)",
            (user_id, d["kind"], d["ticker"], d.get("tracker"), d.get("ibkr")))
        done.append({"kind": d["kind"], "ticker": d["ticker"]})
    return {"ignored": done, "skipped": skipped}


def clear_ignores(conn, user_id: str = "local") -> int:
    _ensure_ignore_table(conn)
    cur = conn.execute("DELETE FROM ibkr_recon_ignores WHERE user_id=?", (user_id,))
    return cur.rowcount


def scheduled_pull(attempts: int = 3, wait: int = 120) -> bool:
    """Evening cron entry: force-refresh the statement caches.

    Runs after the Flex statement lands (~14:00-20:00 Beijing) so page loads
    the next morning — inside IBKR's maintenance window — hit last-good
    instead of a dead gateway. Retries because single failures are common
    even in the good window.

    Usage (launchd, daily 19:10):
        python3 -m backend.services.ibkr_flex
    """
    if not enabled():
        print("IBKR Flex not configured (IBKR_FLEX_TOKEN/QUERY_ID missing)")
        return False
    for i in range(attempts):
        if i:
            time.sleep(wait)
        data = fetch_statement(force=True)
        # a stale last-good fallback is NOT success for the cron — the whole
        # point of the evening run is refreshing that fallback
        if data and data.get("accounts") and not data.get("stale"):
            accts = data["accounts"]
            print(f"✓ Flex statement cached: {len(accts)} account(s), "
                  f"report date {next(iter(accts.values()))['report_date']}")
            return True
        print(f"  attempt {i + 1}/{attempts} failed")
    return False


# Trade and cash actions are separate from changes of cost convention.
#   cash            → sync balance (drift = interest/fees → retained earnings)
#   cost            → separate single-item confirmation only
#   missing_tracker → fresh buy: create position, YTD baseline seeds at cost
#                     (at open the report's basis IS the purchase price)
#   qty  (increase) → buy more: sync qty, re-average our own cost with the
#                     fills — never copy the report's tax-lot basis
#   qty  (decrease) → partial sell: book closed_trade at the real fill price
#                     from the Trades section (same YTD-lock path as the
#                     Close tab), then sync qty; average cost stays put
#   missing_ibkr    → full close: book closed_trade, delete the position
# Sells fall back to a skip ("no_trade_details") when the statement's trade
# executions don't cover the quantity gap — e.g. the sale predates the
# report window — and then the Trade panel is the way.
AUTO_APPLY_KINDS = ("cash", "missing_tracker", "qty", "missing_ibkr")

_CCY_MARKET = {"HKD": "港股", "JPY": "日股", "CNY": "A股"}


def _book_sell(conn, pos_row, sells: list[dict], sold: float, user_id: str, rate: float) -> dict:
    """Book a sell against a tracker position the way the Close tab does:
    realized P&L at the volume-weighted fill price, YTD attribution locked
    while the baseline still describes the lot."""
    from backend.services.portfolio_db import insert_closed_trade, compute_locked_ytd_cny
    avg_px = sum(-t["quantity"] * t["price"] for t in sells) / sold
    realized = (avg_px - pos_row["cost_price"]) * sold - sum(t.get("fee", 0) for t in sells)
    realized_cny = realized * rate
    from backend.services.portfolio_calendar import book_day
    from backend.services.portfolio_db import average_sale
    year = int(sells[-1]["date"][:4]) if sells[-1]["date"] else book_day().year
    native = average_sale(conn, user_id, pos_row["ticker"], pos_row["broker"],
                          year, pos_row["quantity"], sold, realized)
    ytd_locked = native * rate if native is not None else compute_locked_ytd_cny(
        conn, ticker=pos_row["ticker"], broker=pos_row["broker"],
        market=pos_row["market"], currency=pos_row["currency"],
        quantity=sold, close_price=avg_px, realized_pnl=realized,
        realized_pnl_cny=realized_cny, user_id=user_id, year=year)
    insert_closed_trade(
        conn, ticker=pos_row["ticker"], name=pos_row["name"],
        market=pos_row["market"], broker=pos_row["broker"],
        currency=pos_row["currency"], realized_pnl=realized,
        realized_pnl_cny=realized_cny, quantity=sold,
        cost_price=pos_row["cost_price"], close_price=avg_px,
        close_date=sells[-1]["date"] or None,
        ytd_pnl_cny_locked=ytd_locked, user_id=user_id)
    return {"sold": sold, "avg_px": avg_px, "realized": realized}


def apply_diffs(conn, items: list[dict], user_id: str = "local",
                broker_prefix: str = "盈透", *, revision=None) -> dict:
    """Apply selected reconciliation differences to the tracker.

    Values come from the server-side statement, never from the client:
    each requested (kind, ticker) is re-derived against the current diff
    list and applied with the Flex number. Anything stale, ambiguous or
    manual-only lands in `skipped` with a reason.
    """
    fetched = fetch_statement()
    stmt = _pick_statement(fetched, conn)
    def reject(reason):
        return {"applied": [], "skipped": [
            {"kind": it.get("kind"), "ticker": it.get("ticker"), "reason": reason} for it in items]}
    if not stmt:
        return reject("no_statement")
    if _statement_status(fetched, stmt) not in ("current", "earlier"):
        return reject("cached_statement")
    cost_request = any(i.get("kind") == "cost" or "confirmed_cost" in i for i in items)
    if cost_request and (len(items) != 1 or items[0].get("kind") != "cost"
                         or not revision or items[0].get("confirmed_cost") is None):
        return reject("confirm_cost")
    report = _iso(stmt["report_date"])
    fx = {}
    if (any(i.get("kind") == "missing_ibkr" for i in items)
            or any(i.get("kind") == "qty" and any(t["ticker"] == i.get("ticker") and t["quantity"] < 0
                   for t in stmt.get("trades", [])) for i in items)):
        from backend.services.portfolio_prices import get_fx_rates
        fx = get_fx_rates(db_path=db.connection_path(conn))
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    recon = reconcile(conn, user_id, broker_prefix, _source=fetched)
    if not _matches_preview(recon, revision):
        return reject("stale_diff")
    brokers = _matching_brokers(conn, user_id, broker_prefix, stmt)
    if brokers is None:
        return reject("ambiguous_accounts")
    if conn.execute("SELECT 1 FROM portfolio_activity WHERE user_id=? AND broker LIKE ? AND day>? LIMIT 1",
                    (user_id, broker_prefix + "%", report)).fetchone() or conn.execute(
            "SELECT 1 FROM deposit_history WHERE user_id=? AND broker LIKE ? AND deposit_date>? LIMIT 1",
            (user_id, broker_prefix + "%", report)).fetchone():
        return reject("newer_activity")
    checks = {d["ticker"]: d["buy_check"] for d in recon["diffs"] if d.get("buy_check")}
    current = {(d["kind"], d["ticker"]) for d in recon["diffs"]}
    if cost_request:
        current |= {("cost", n["ticker"]) for n in recon["cost_notes"]
                    if n["can_confirm_cost"] and n["ibkr"] == items[0]["confirmed_cost"]}
    flex = {p["ticker"]: p for p in stmt["positions"]}

    # A bulk confirmation is one decision. Avoid cash-only commits if a
    # sale fails its fill or FX checks after an earlier item was accepted.
    conn.execute("SAVEPOINT flex_selection")
    applied, skipped = [], []
    seen = set()
    for item in items:
        kind, tk = item.get("kind"), item.get("ticker")
        it = {"kind": kind, "ticker": tk}
        confirmation = item.get("confirmed_add")
        if (kind, tk) in seen or (confirmation is not None and (kind != "qty" or len(items) != 1)):
            skipped.append({**it, "reason": "stale_diff"})
            continue
        seen.add((kind, tk))
        if kind not in AUTO_APPLY_KINDS and not cost_request:
            skipped.append({**it, "reason": "manual_only"})
            continue
        if (kind, tk) not in current:
            # statement moved on since the banner rendered — don't write
            skipped.append({**it, "reason": "stale_diff"})
            continue
        fp = flex.get(tk)
        trades = [t for t in stmt.get("trades", []) if t["ticker"] == tk]
        if kind != "cash":
            if fp and (sum(p["ticker"] == tk for p in stmt["positions"]) != 1
                       or not fp.get("currency") or not math.isfinite(fp["quantity"])
                       or fp["quantity"] <= 0 or not math.isfinite(fp["cost_price"])
                       or (kind in ("cost", "missing_tracker") and fp["cost_price"] <= 0)):
                skipped.append({**it, "reason": "invalid_position"})
                continue
        if kind == "cost":
            row = conn.execute(
                "SELECT broker,currency,quantity FROM positions WHERE ticker=? AND user_id=? "
                "AND broker LIKE ? AND quantity > 0 AND status='open'",
                (tk, user_id, broker_prefix + "%")).fetchone()
            if (fp is None or row is None or fp["currency"] != row[1]
                    or abs(fp["quantity"] - row[2]) > _QTY_TOL):
                skipped.append({**it, "reason": "not_found"})
                continue
            portfolio_daily.record(conn, user_id, row[0], "", "", row[1], 0, None, day=report)
            conn.execute(
                "UPDATE positions SET cost_price=?, "
                "updated_at=datetime('now','localtime') "
                "WHERE ticker=? AND broker=? AND user_id=? AND status='open' AND quantity>0",
                (fp["cost_price"], tk, row[0], user_id))
            applied.append({"kind": kind, "ticker": tk,
                            "value": fp["cost_price"]})
        elif kind == "missing_tracker":
            fp = flex.get(tk)
            if fp is None:
                skipped.append({**it, "reason": "not_found"})
                continue
            # guard against ticker-convention mismatches (GOOG vs GOOGL):
            # never create on top of an existing row
            exists = conn.execute(
                "SELECT 1 FROM positions WHERE ticker=? AND user_id=? "
                "AND broker LIKE ? AND quantity > 0",
                (tk, user_id, broker_prefix + "%")).fetchone()
            if exists:
                skipped.append({**it, "reason": "already_exists"})
                continue
            broker = next(iter(brokers), broker_prefix + stmt["account"])
            market = _CCY_MARKET.get(fp["currency"] or "", "美股")
            if trades and (not _safe_fills(trades, report, fp["currency"]) or
                           any(t["quantity"] < 0 for t in trades) or
                           abs(sum(t["quantity"] for t in trades) - fp["quantity"]) > _QTY_TOL):
                skipped.append({**it, "reason": "no_trade_details"})
                continue
            _record_fills(conn, user_id, broker, tk, market, trades)
            if not trades:
                portfolio_daily.record(conn, user_id, broker, tk, market, fp["currency"],
                                       fp["quantity"], None, day=report)
            from backend.services.portfolio_db import upsert_position
            upsert_position(conn, tk, fp.get("name") or tk, market, broker,
                            fp["currency"], fp["quantity"], fp["cost_price"],
                            user_id=user_id)
            conn.execute("UPDATE positions SET created_at=? WHERE user_id=? AND ticker=? AND broker=?",
                         (report, user_id, tk, broker))
            applied.append({"kind": kind, "ticker": tk,
                            "value": fp["quantity"]})
        elif kind in ("qty", "missing_ibkr"):
            if checks.get(tk, {}).get("block") == "ambiguous_accounts":
                skipped.append({**it, "reason": "ambiguous_accounts"})
                continue
            pos_row = conn.execute(
                "SELECT ticker, name, market, broker, currency, quantity, cost_price "
                "FROM positions WHERE ticker=? AND user_id=? AND broker LIKE ? "
                "AND quantity > 0",
                (tk, user_id, broker_prefix + "%")).fetchone()
            if pos_row is None:
                skipped.append({**it, "reason": "not_found"})
                continue
            fp = flex.get(tk)
            target_qty = fp["quantity"] if fp else 0.0
            delta = target_qty - pos_row["quantity"]
            if (fp and fp["currency"] != pos_row["currency"] or
                    not _safe_fills(trades, report, pos_row["currency"]) or
                    any(t["quantity"] * delta <= 0 for t in trades)):
                skipped.append({**it, "reason": "invalid_fills"})
                continue
            if confirmation is not None and delta <= _QTY_TOL:
                skipped.append({**it, "reason": "stale_diff"})
                continue
            if delta > _QTY_TOL:
                check = checks.get(tk)
                if not check or pos_row["broker"] != check["broker"] or abs(check["gap"] - delta) > _QTY_TOL:
                    skipped.append({**it, "reason": "stale_diff"})
                    continue
                block = check.get("block")
                if confirmation is not None:
                    # A separately confirmed position correction never posts a cash leg.
                    expected = {"account": stmt.get("account"), "report_date": stmt.get("report_date"),
                                "broker": pos_row["broker"], "currency": pos_row["currency"],
                                "before": pos_row["quantity"], "after": target_qty, "cost": pos_row["cost_price"]}
                    new_cost = confirmation.get("average")
                    if (block != "no_trade_details" or not expected["account"] or expected["account"] == "?"
                            or not expected["report_date"] or any(confirmation.get(k) != v for k,v in expected.items())
                            or not isinstance(new_cost, (float, int)) or not math.isfinite(new_cost) or new_cost <= 0):
                        skipped.append({**it, "reason": "stale_diff"})
                        continue
                elif block:
                    skipped.append({**it, "reason": block})
                    continue
                else:
                    # Recomputed on the server under the same transaction as the write.
                    new_cost = check["new_cost"]
                updated = conn.execute(
                    "UPDATE positions SET quantity=?, cost_price=?, updated_at=datetime('now','localtime') "
                    "WHERE ticker=? AND broker=? AND user_id=? AND quantity=? AND cost_price IS ? AND status='open'",
                    (target_qty, new_cost, tk, pos_row["broker"], user_id, pos_row["quantity"], pos_row["cost_price"]))
                if updated.rowcount != 1:
                    skipped.append({**it, "reason": "stale_diff"})
                    continue
                if confirmation:
                    portfolio_daily.record(conn, user_id, pos_row["broker"], tk, pos_row["market"],
                                           pos_row["currency"], delta, None, day=report)
                else:
                    _record_fills(conn, user_id, pos_row["broker"], tk, pos_row["market"], trades)
                applied.append({"kind": kind, "ticker": tk, "value": target_qty})
            elif delta < -_QTY_TOL:
                # sold — need real fills covering the whole gap
                sells = [t for t in (stmt or {}).get("trades", [])
                         if t["ticker"] == tk and t["quantity"] < 0 and t["price"] > 0]
                sold = -sum(t["quantity"] for t in sells)
                if abs(sold - (-delta)) > _QTY_TOL:
                    skipped.append({**it, "reason": "no_trade_details"})
                    continue
                rate = fx.get(pos_row["currency"])
                if not valid_rate(pos_row["currency"], rate):
                    skipped.append({**it, "reason": "missing_fx"})
                    continue
                _book_sell(conn, pos_row, sells, sold, user_id, rate)
                _record_fills(conn, user_id, pos_row["broker"], tk, pos_row["market"], sells)
                if target_qty > _QTY_TOL:
                    # Average-cost account: a partial sell leaves the average
                    # untouched. (Flex's basis moves here — it drops whichever
                    # lots FIFO consumed — which is exactly the divergence we
                    # must not import.)
                    conn.execute(
                        "UPDATE positions SET quantity=?, "
                        "updated_at=datetime('now','localtime') "
                        "WHERE ticker=? AND broker=? AND user_id=?",
                        (target_qty, tk, pos_row["broker"], user_id))
                else:
                    conn.execute(
                        "DELETE FROM positions WHERE ticker=? AND broker=? AND user_id=?",
                        (tk, pos_row["broker"], user_id))
                applied.append({"kind": kind, "ticker": tk, "value": target_qty})
            else:
                skipped.append({**it, "reason": "stale_diff"})
        else:  # cash — ticker field carries the currency
            amt = (stmt or {}).get("cash", {}).get(tk)
            if amt is None or not math.isfinite(amt):
                skipped.append({**it, "reason": "not_found"})
                continue
            rows = conn.execute(
                "SELECT account FROM cash_balances WHERE user_id=? "
                "AND account LIKE ? AND currency=?",
                (user_id, broker_prefix + "%", tk)).fetchall()
            if len(rows) > 1:
                # several sub-accounts share the prefix — can't tell which
                # one drifted; leave it to the Manage panel
                skipped.append({**it, "reason": "ambiguous_accounts"})
                continue
            if rows:
                account = rows[0][0]
            else:
                # currency the tracker doesn't hold yet — reuse the account
                # name of existing broker rows, else derive from the statement
                account = next(iter(brokers), broker_prefix + stmt["account"])
            from backend.services.portfolio_db import upsert_cash
            portfolio_daily.record(conn, user_id, account, "", "", tk, 0, None, day=report)
            upsert_cash(conn, account, tk, amt, user_id=user_id)
            applied.append({"kind": kind, "ticker": tk, "value": amt})
    if applied and skipped:
        conn.execute("ROLLBACK TO flex_selection")
        skipped.extend({"kind": a["kind"], "ticker": a["ticker"], "reason": "batch_rollback"} for a in applied)
        applied = []
    conn.execute("RELEASE flex_selection")
    return {"applied": applied, "skipped": skipped,
            "report_date": recon["report_date"]}


if __name__ == "__main__":
    import sys
    from datetime import datetime as _dt
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
    except ImportError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    print(f"[{_dt.now():%Y-%m-%d %H:%M:%S}] IBKR Flex scheduled pull")
    ok = scheduled_pull()
    sys.exit(0 if ok else 1)
