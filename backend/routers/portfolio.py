# Copyright (c) 2025-2026 Alan He. Licensed under AGPL-3.0. See LICENSE.
"""Portfolio Tracker API — positions, cash, snapshots, KPI.

All data lives in a local SQLite database (PORTFOLIO_DB_PATH env var).
This router is only active when the database file exists, keeping the
public deployment unaffected.
"""

from __future__ import annotations

import csv
from datetime import date
from backend.services import portfolio_benchmarks, portfolio_events, portfolio_daily, portfolio_db as ledger, portfolio_marks
from backend.services.portfolio_fx import MissingFX, required_rate, valid_rate
from backend.services.portfolio_calendar import book_day, priced_on
import io
import logging
import os
import sqlite3
import secrets
from typing import Annotated, Literal, Optional

from fastapi import Request as APIRequest, APIRouter, BackgroundTasks, Header, HTTPException, Query, UploadFile, File, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, FiniteFloat

from backend.routers.auth import get_current_user

logger = logging.getLogger("valuescope.portfolio.api")

def _portfolio_access(request: APIRequest, user_id: str = Depends(get_current_user)):
    """Keep the single-owner local workflow, require identity on Railway."""
    if not (os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("PORTFOLIO_REQUIRE_AUTH") == "1"):
        return
    route = request.scope["route"].name
    if route == "download_import_template":
        return  # public static example, includes no account data
    if not user_id or user_id == "local":
        raise HTTPException(401, "Sign in to use Portfolio Tracker")
    if route == "switch_portfolio":
        raise HTTPException(403, "Database switching is local only")
    if route.startswith("ibkr_recon") and user_id != os.getenv("IBKR_OWNER_USER_ID"):
        raise HTTPException(403, "Local or designated owner only")


def _book_key(path):
    import hashlib
    return hashlib.sha256(os.path.realpath(path).encode()).hexdigest()[:24]


async def _bind_book(request: APIRequest):
    path = ledger.current_path()
    key = request.query_params.get("book")
    if key is not None:
        choices = [p for _, p in ledger.PORTFOLIOS if _book_key(p) == key]
        if len(choices) != 1 or not os.path.isfile(choices[0]):
            raise HTTPException(409, "账本已变更，请刷新")
        if (os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("PORTFOLIO_REQUIRE_AUTH") == "1") and choices[0] != path:
            raise HTTPException(403, "Database switching is local only")
        path = choices[0]
    elif len(ledger.PORTFOLIOS) > 1 and request.method != "GET" and request.scope["route"].name != "switch_portfolio":
        raise HTTPException(409, "未指定账本，请刷新组合页")
    if len(ledger.PORTFOLIOS) > 1 and key is None and request.scope["route"].name == "ibkr_recon":
        raise HTTPException(409, "请先绑定账本")
    with ledger.bind_portfolio(path):
        try:
            yield
        except MissingFX as exc:
            raise HTTPException(503, str(exc)) from exc


router = APIRouter(dependencies=[Depends(_portfolio_access), Depends(_bind_book)])

# ── Helpers ──────────────────────────────────────────────

def _require_db() -> str:
    """Return DB_PATH, auto-creating if missing."""
    path = ledger.current_path()
    if not os.path.exists(path):
        if ledger.PORTFOLIOS:
            raise HTTPException(409, "账本文件缺失")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        from backend.services.portfolio_db import init_db
        init_db(path)
        logger.info("Auto-created portfolio DB at %s", path)
    return path


def _query(path: str, sql: str, params=()):
    """Execute SQL and return list of dicts."""
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


# ── Pydantic models ──────────────────────────────────────

class PositionIn(BaseModel):
    ticker: str
    name: str
    market: str
    broker: str
    quantity: FiniteFloat = Field(gt=0)
    cost_price: FiniteFloat
    currency: str = "CNY"
    status: str = "open"
    previous_broker: str | None = None


class CashIn(BaseModel):
    account: str
    currency: str
    balance: FiniteFloat


class AccountSettingIn(BaseModel):
    broker: str
    capital_mode: str = "cost"  # 'cost' or 'deposit'
    deposit_cny: float = 0
    deposit_fx: float = 1.0
    notes: str = ""
    cost_method: str = "diluted"  # 'diluted' (re-avg on sell) or 'average' (IBKR)
    hk_connect: bool = False  # 港股通: HK sale proceeds settle in CNY


class DepositRecordIn(BaseModel):
    broker: str
    amount_cny: FiniteFloat  # signed: deposit > 0, withdrawal < 0
    fx_rate: FiniteFloat = Field(default=1.0, gt=0)
    deposit_date: str = ""
    notes: str = ""
    currency: str = "CNY"
    amount: Optional[FiniteFloat] = None  # original-currency amount (defaults to amount_cny / fx_rate)
    update_cash: bool = False  # also move the matching cash balance


class MarginIn(BaseModel):
    broker: str
    category: str  # 'in_house' or 'off_exchange'
    currency: str = "CNY"
    amount: FiniteFloat


class ClosedTradeIn(BaseModel):
    ticker: str
    name: str
    market: str
    broker: str
    quantity: float
    buy_price: float
    sell_price: float
    realized_pnl: float
    realized_pnl_cny: float
    currency: str = "CNY"


# ── Endpoints ────────────────────────────────────────────

SNAPSHOT_MAX = 3660


@router.get("/runtime")
def portfolio_runtime():
    """No account access. Lets the local launcher verify both sides of the proxy."""
    return {"portfolio_api": "5.6", "snapshot_limit": SNAPSHOT_MAX,
            "instance": _RUNTIME_INSTANCE}


_RUNTIME_INSTANCE = secrets.token_hex(8)


@router.get("/status")
def portfolio_status(user_id: Optional[str] = Depends(get_current_user)):
    """Check if portfolio feature is available.

    For logged-in users, auto-create the database so the onboarding
    flow (account setup, import templates) is shown instead of a
    technical 'not configured' error.
    """
    path = ledger.current_path()
    if not ledger.PORTFOLIOS and not os.path.exists(path) and user_id and user_id != "local":
        os.makedirs(os.path.dirname(path), exist_ok=True)
        from backend.services.portfolio_db import init_db
        init_db(path)
        logger.info("Auto-created portfolio DB for user %s at %s", user_id, path)
    exists = os.path.exists(path)
    return {"available": exists}


@router.get("/portfolios")
def list_portfolios():
    """Return available portfolios and which is currently active."""
    from backend.services.portfolio_db import PORTFOLIOS
    active = _book_key(ledger.current_path())
    items = [{"name": name, "key": _book_key(path), "active": _book_key(path) == active}
             for name, path in PORTFOLIOS]
    if not items:
        items = [{"name": "Default", "active": True}]
    return items


@router.post("/portfolios/switch")
def switch_portfolio(name: str = Query(...)):
    """Switch the active portfolio DB by name."""
    from backend.services.portfolio_db import PORTFOLIOS, set_active_portfolio, init_db
    for pname, ppath in PORTFOLIOS:
        if pname == name:
            if not os.path.isfile(ppath):
                raise HTTPException(409, "账本文件缺失")
            init_db(ppath)
            set_active_portfolio(ppath)
            return {"active": name, "key": _book_key(ppath)}
    raise HTTPException(404, f"Portfolio '{name}' not found")


@router.get("/positions")
def list_positions(status: str = Query("open", pattern="^(open|closed|all)$"), user_id: str = Depends(get_current_user)):
    """List portfolio positions."""
    path = _require_db()
    if status == "all":
        sql = "SELECT * FROM positions WHERE user_id=? ORDER BY market, broker, name"
        return _query(path, sql, (user_id,))
    else:
        sql = "SELECT * FROM positions WHERE status=? AND user_id=? ORDER BY market, broker, name"
        return _query(path, sql, (status, user_id))


@router.post("/positions")
def upsert_position_api(pos: PositionIn, user_id: str = Depends(get_current_user)):
    """Create or update a position (upsert by ticker+broker)."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, upsert_position, get_conn
    init_db(path)
    with get_conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if pos.previous_broker and pos.previous_broker != pos.broker:
            args = (pos.broker, pos.ticker, pos.previous_broker, user_id)
            try:
                moved = conn.execute("UPDATE positions SET broker=? WHERE ticker=? AND broker=? AND user_id=?", args)
                if not moved.rowcount:
                    raise HTTPException(409, "Original position no longer exists")
                conn.execute("UPDATE portfolio_activity SET broker=? WHERE ticker=? AND broker=? AND user_id=? AND day=?",
                             (*args, book_day().isoformat()))
                conn.execute("UPDATE ytd_baseline_prices SET broker=? WHERE ticker=? AND broker=? AND user_id=? AND year=?",
                             (*args, book_day().year))
            except sqlite3.IntegrityError as exc:
                raise HTTPException(409, "Position or opening price already exists at that broker") from exc
        previous = conn.execute(
            "SELECT quantity,cost_price,currency,market FROM positions WHERE ticker=? AND broker=? AND user_id=?",
            (pos.ticker, pos.broker, user_id)).fetchone()
        if previous and previous[0] != pos.quantity:
            portfolio_daily.record(conn, user_id, pos.broker, pos.ticker, pos.market, pos.currency,
                                   pos.quantity - previous[0], None)
        elif previous and (tuple(previous)[1:] != (pos.cost_price, pos.currency, pos.market)
                           or (pos.previous_broker and pos.previous_broker != pos.broker)):
            # Cost and account corrections affect the opening basis even without a fill.
            portfolio_daily.record(conn, user_id, pos.broker, "", "", pos.currency, 0, None)
        upsert_position(
            conn, ticker=pos.ticker, name=pos.name, market=pos.market,
            broker=pos.broker, quantity=pos.quantity,
            cost_price=pos.cost_price, currency=pos.currency, user_id=user_id,
        )
        conn.commit()
    return {"ok": True}


@router.delete("/positions/{ticker}/{broker}")
def delete_position_api(ticker: str, broker: str, user_id: str = Depends(get_current_user)):
    """Delete a position by ticker+broker."""
    path = _require_db()
    ledger.init_db(path)
    with ledger.get_conn(path) as conn:
        cursor = conn.execute(
            "DELETE FROM positions WHERE ticker=? AND broker=? AND user_id=?", (ticker, broker, user_id)
        )
        if cursor.rowcount:
            portfolio_daily.record(conn, user_id, broker, "", "", "", 0, None)
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Position not found")
    return {"ok": True}


class TradeIn(PositionIn):
    side: Literal["buy", "sell"]
    price: FiniteFloat = Field(gt=0)
    fee: FiniteFloat = Field(default=0, ge=0)
    expected_qty: FiniteFloat = Field(ge=0)
    expected_cost: FiniteFloat
    fx: FiniteFloat = Field(gt=0)
    credit_cash: bool = True
    diluted: bool = False
    cash_currency: str


@router.post("/trade")
def book_trade(trade: TradeIn, user_id: str = Depends(get_current_user)):
    """One ticket, one commit. cost_price is the confirmed remaining cost
    (the ticket permits a broker rounding adjustment)."""
    from backend.services import portfolio_db as db
    path = _require_db()
    db.init_db(path)
    tk, br, qty = trade.ticker, trade.broker, trade.quantity
    with db.get_conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        day = book_day()
        pos = conn.execute("SELECT * FROM positions WHERE user_id=? AND ticker=? AND broker=?",
                           (user_id, tk, br)).fetchone()
        before = pos["quantity"] if pos else 0
        if before != trade.expected_qty or (pos and (
                pos["cost_price"] != trade.expected_cost or pos["currency"] != trade.currency
                or pos["market"] != trade.market or pos["status"] != "open")):
            raise HTTPException(409, "Position changed. Refresh before trading.")
        settings = conn.execute("SELECT cost_method,hk_connect FROM account_settings "
                                "WHERE user_id=? AND broker=?", (user_id, br)).fetchone()
        average = trade.market == "基金" or bool(settings and settings[0] == "average")
        ccy = "CNY" if settings and settings[1] and trade.market == "港股" else trade.currency
        if ccy != trade.cash_currency or not valid_rate(trade.currency, trade.fx):
            raise HTTPException(409, "Check settlement currency")
        amount = trade.price * qty
        if trade.side == "buy":
            remaining = before + qty
            cash = -amount - trade.fee
        else:
            if not pos or qty > before or trade.fee > amount:
                raise HTTPException(422, "Invalid sale quantity or fee")
            remaining = before - qty
            cash = amount - trade.fee
            if trade.diluted != (not average and remaining > 0):
                raise HTTPException(409, "Check cost method")
            if not trade.diluted:
                realized = cash - pos["cost_price"] * qty
                native = db.average_sale(conn, user_id, tk, br, day.year, before,
                                         qty, realized) if average else None
                locked = native * trade.fx if native is not None else db.compute_locked_ytd_cny(
                    conn, tk, br, trade.market, trade.currency, qty, trade.price, realized,
                    realized * trade.fx, user_id, day.year)
                db.insert_closed_trade(conn, tk, pos["name"], trade.market, br, trade.currency,
                    realized, close_date=day.isoformat(), quantity=qty, cost_price=pos["cost_price"],
                    close_price=trade.price, realized_pnl_cny=realized * trade.fx,
                    ytd_pnl_cny_locked=locked, user_id=user_id)
        portfolio_daily.record(conn, user_id, br, tk, trade.market, trade.currency,
                               qty if trade.side == "buy" else -qty, trade.price, trade.fee, day.isoformat())
        if remaining:
            cost = pos["cost_price"] if trade.side == "sell" and average else trade.cost_price
            db.upsert_position(conn, tk, trade.name, trade.market, br, trade.currency,
                               remaining, cost, user_id)
        else:
            conn.execute("DELETE FROM positions WHERE user_id=? AND ticker=? AND broker=?",
                         (user_id, tk, br))
        if trade.side == "buy" or trade.credit_cash:
            if ccy != trade.currency:
                cash *= trade.fx
            bal = conn.execute("SELECT balance FROM cash_balances WHERE user_id=? AND account=? "
                               "AND currency=?", (user_id, br, ccy)).fetchone()
            db.upsert_cash(conn, br, ccy, (bal[0] if bal else 0) + cash, user_id=user_id)
    return {"ok": True}


@router.get("/closed-trades")
def list_closed_trades(user_id: str = Depends(get_current_user)):
    """List all closed (realized) trades."""
    path = _require_db()
    return _query(path, "SELECT * FROM closed_trades WHERE user_id=? ORDER BY market, abs(realized_pnl) DESC", (user_id,))


@router.post("/closed-trades")
def add_closed_trade(trade: ClosedTradeIn, user_id: str = Depends(get_current_user)):
    """Record a closed trade."""
    path = _require_db()
    from backend.services.portfolio_db import (
        init_db, insert_closed_trade, get_conn, compute_locked_ytd_cny,
    )
    init_db(path)
    with get_conn(path) as conn:
        # Lock this sale's YTD attribution now, while the baseline still
        # describes the lot being sold — immune to later baseline resets
        # (full close + re-buy) and FX drift.
        ytd_locked = compute_locked_ytd_cny(
            conn, ticker=trade.ticker, broker=trade.broker, market=trade.market,
            currency=trade.currency, quantity=trade.quantity,
            close_price=trade.sell_price, realized_pnl=trade.realized_pnl,
            realized_pnl_cny=trade.realized_pnl_cny, user_id=user_id,
        )
        insert_closed_trade(
            conn, ticker=trade.ticker, name=trade.name, market=trade.market,
            broker=trade.broker, currency=trade.currency,
            realized_pnl=trade.realized_pnl,
            realized_pnl_cny=trade.realized_pnl_cny,
            quantity=trade.quantity,
            cost_price=trade.buy_price, close_price=trade.sell_price,
            close_date=book_day().isoformat(),
            ytd_pnl_cny_locked=ytd_locked,
            user_id=user_id,
        )
        conn.commit()
    return {"ok": True}


@router.get("/cash")
def list_cash(user_id: str = Depends(get_current_user)):
    """List cash balances across all accounts."""
    path = _require_db()
    return _query(path, "SELECT * FROM cash_balances WHERE user_id=? ORDER BY account", (user_id,))


@router.post("/cash")
def update_cash(cash: CashIn, user_id: str = Depends(get_current_user)):
    """Update cash balance for an account."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, upsert_cash, get_conn
    init_db(path)
    with get_conn(path) as conn:
        portfolio_daily.record(conn, user_id, cash.account, "", "", cash.currency, 0, None)
        upsert_cash(conn, account=cash.account, currency=cash.currency, balance=cash.balance, user_id=user_id)
        conn.commit()
    return {"ok": True}


@router.delete("/cash/{account}/{currency}")
def delete_cash_api(account: str, currency: str, user_id: str = Depends(get_current_user)):
    """Delete a cash balance row by account+currency."""
    path = _require_db()
    ledger.init_db(path)
    with ledger.get_conn(path) as conn:
        cursor = conn.execute(
            "DELETE FROM cash_balances WHERE account=? AND currency=? AND user_id=?",
            (account, currency, user_id))
        if cursor.rowcount:
            portfolio_daily.record(conn, user_id, account, "", "", currency, 0, None)
        conn.commit()
    if cursor.rowcount == 0:
        raise HTTPException(404, "Cash row not found")
    return {"ok": True}


@router.get("/account-settings")
def list_account_settings(user_id: str = Depends(get_current_user)):
    """List all account capital settings."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, get_account_settings, get_conn
    init_db(path)
    with get_conn(path) as conn:
        return get_account_settings(conn, user_id=user_id)


@router.post("/account-settings")
def upsert_account_setting_api(setting: AccountSettingIn, user_id: str = Depends(get_current_user)):
    """Create or update account capital settings."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, upsert_account_setting, get_conn
    init_db(path)
    with get_conn(path) as conn:
        upsert_account_setting(
            conn, broker=setting.broker, capital_mode=setting.capital_mode,
            deposit_cny=setting.deposit_cny, deposit_fx=setting.deposit_fx,
            notes=setting.notes, cost_method=setting.cost_method, user_id=user_id,
            hk_connect=setting.hk_connect,
        )
        conn.commit()
    return {"ok": True}


@router.delete("/account-settings/{broker}")
def delete_account_setting_api(broker: str, user_id: str = Depends(get_current_user)):
    """Delete account capital settings (reverts to cost mode)."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, delete_account_setting, get_conn
    init_db(path)
    with get_conn(path) as conn:
        affected = delete_account_setting(conn, broker, user_id=user_id)
        conn.commit()
        if affected == 0:
            raise HTTPException(status_code=404, detail="Account setting not found")
    return {"ok": True}


class MergeAccountRequest(BaseModel):
    source: str       # account to merge FROM (will be deleted)
    target: str       # account to merge INTO (will be kept)


@router.post("/merge-accounts")
def merge_accounts(req: MergeAccountRequest, user_id: str = Depends(get_current_user)):
    """Merge one account into another: rename all records from source to target, then delete source settings."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, get_conn
    init_db(path)

    if req.source == req.target:
        raise HTTPException(status_code=400, detail="Source and target must be different")

    with get_conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Count affected records
        counts = {}
        for table, col in [("positions", "broker"), ("cash_balances", "account"),
                           ("closed_trades", "broker"), ("deposit_history", "broker")]:
            try:
                cur = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=? AND user_id=?",
                                   (req.source, user_id))
                counts[table] = cur.fetchone()[0]
            except Exception:
                counts[table] = 0

        if sum(counts.values()) == 0:
            # No records to merge — just check if source account_settings exists
            cur = conn.execute("SELECT COUNT(*) FROM account_settings WHERE broker=? AND user_id=?",
                               (req.source, user_id))
            if cur.fetchone()[0] == 0:
                raise HTTPException(status_code=404, detail=f"Account '{req.source}' not found")

        # No partial merges. Never orphan opening prices, leverage or cost settings.
        source = conn.execute("SELECT cost_method,hk_connect FROM account_settings WHERE broker=? AND user_id=?",
                              (req.source, user_id)).fetchone()
        target = conn.execute("SELECT cost_method,hk_connect FROM account_settings WHERE broker=? AND user_id=?",
                              (req.target, user_id)).fetchone()
        if source and target and tuple(source) != tuple(target):
            raise HTTPException(409, "Accounts have incompatible cost or settlement methods")
        try:
            for table in ("positions", "closed_trades", "deposit_history", "ytd_baseline_prices", "margin_balances", "portfolio_activity"):
                conn.execute(f"UPDATE {table} SET broker=? WHERE broker=? AND user_id=?",
                             (req.target, req.source, user_id))
            if not target:
                conn.execute("UPDATE account_settings SET broker=? WHERE broker=? AND user_id=?",
                             (req.target, req.source, user_id))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Conflicting positions, opening prices or loans. No changes made.") from exc

        # Cash balances: merge by summing if target already has same currency entry
        try:
            source_cash = conn.execute(
                "SELECT currency, balance FROM cash_balances WHERE account=? AND user_id=?",
                (req.source, user_id)
            ).fetchall()
            for currency, balance in source_cash:
                existing = conn.execute(
                    "SELECT balance FROM cash_balances WHERE account=? AND currency=? AND user_id=?",
                    (req.target, currency, user_id)
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE cash_balances SET balance=?, updated_at=datetime('now','localtime') "
                        "WHERE account=? AND currency=? AND user_id=?",
                        (existing[0] + balance, req.target, currency, user_id)
                    )
                else:
                    conn.execute(
                        "UPDATE cash_balances SET account=? WHERE account=? AND currency=? AND user_id=?",
                        (req.target, req.source, currency, user_id)
                    )
            # Delete any remaining source cash rows
            conn.execute("DELETE FROM cash_balances WHERE account=? AND user_id=?",
                         (req.source, user_id))
        except sqlite3.Error as exc:
            raise HTTPException(409, "Cannot merge cash balances") from exc

        # Delete source account_settings
        conn.execute("DELETE FROM account_settings WHERE broker=? AND user_id=?",
                     (req.source, user_id))

        conn.commit()

    return {
        "ok": True,
        "merged": counts,
        "message": f"Merged '{req.source}' into '{req.target}'",
    }


@router.get("/flows")
def list_all_flows(limit: int = Query(200, ge=1, le=1000),
                   user_id: str = Depends(get_current_user)):
    """All cash-flow records across brokers, newest first (Flows tab)."""
    path = _require_db()
    return _query(path, """
        SELECT * FROM deposit_history WHERE user_id=?
        ORDER BY COALESCE(deposit_date, substr(created_at, 1, 10)) DESC, id DESC
        LIMIT ?
    """, (user_id, limit))


@router.get("/deposit-history/{broker}")
def list_deposit_history(broker: str, user_id: str = Depends(get_current_user)):
    """List deposit history records for a broker."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, get_deposit_history, get_conn
    init_db(path)
    with get_conn(path) as conn:
        return get_deposit_history(conn, broker, user_id=user_id)


@router.post("/deposit-history")
def add_deposit_record_api(data: DepositRecordIn, user_id: str = Depends(get_current_user)):
    """Add a deposit record and auto-recalculate totals."""
    try:
        if (data.currency != "CNY" and "fx_rate" not in data.model_fields_set) or not valid_rate(data.currency, data.fx_rate):
            raise HTTPException(422, "请核对资金汇率")
        if not data.amount_cny or (data.amount is not None and data.amount * data.amount_cny <= 0):
            raise HTTPException(422, "Invalid flow amount")
        day = date.fromisoformat(data.deposit_date)
        if day.isoformat() != data.deposit_date or day > book_day():
            raise ValueError
    except ValueError:
        raise HTTPException(422, "请输入有效的资金日期，不能晚于当前记账日（北京时间 06:00 换日）")
    path = _require_db()
    from backend.services.portfolio_db import init_db, add_deposit_record, get_conn
    init_db(path)
    with get_conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        add_deposit_record(conn, data.broker, data.amount_cny,
                           data.fx_rate, data.deposit_date, data.notes, user_id=user_id,
                           currency=data.currency, amount=data.amount,
                           update_cash=data.update_cash)
        conn.commit()
    return {"ok": True}


@router.delete("/deposit-history/{record_id}")
def delete_deposit_record_api(record_id: int,
                              force: bool = Query(False),
                              user_id: str = Depends(get_current_user)):
    """Delete a cash-flow record and recalculate totals.

    A flow the daily snapshot has already folded into units is refused with
    409 — deleting it would move NAV with no matching units change, i.e. a
    phantom gain/loss on the TWR curve. Book a reverse flow instead, or pass
    force=true for genuine data repair.
    """
    path = _require_db()
    from backend.services.portfolio_db import init_db, delete_deposit_record, get_conn
    init_db(path)
    with get_conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        res = delete_deposit_record(conn, record_id, user_id=user_id, force=force)
        if res["deleted"]:
            portfolio_daily.record(conn, user_id, "", "", "", "", 0, None)
        conn.commit()
        if res["reason"] == "not_found":
            raise HTTPException(status_code=404, detail="Record not found")
        if not res["deleted"]:
            raise HTTPException(status_code=409, detail={
                "error_code": "flow_already_unitized",
                "message": (f"这笔流水已在 {res['unitized_on']} 的快照里折算成份额，"
                            "删除会让单位净值凭空跳动。正确做法是记一笔等额反向流水；"
                            "确需修数据可强制删除（现金不会回滚）。"),
            })
    return {"ok": True, **res}


@router.get("/margin")
def list_margin(user_id: str = Depends(get_current_user)):
    """List margin/leverage balances."""
    path = _require_db()
    return _query(path, "SELECT * FROM margin_balances WHERE user_id=? ORDER BY broker", (user_id,))


@router.post("/margin")
def update_margin(m: MarginIn, user_id: str = Depends(get_current_user)):
    """Update a margin/leverage balance."""
    path = _require_db()
    from backend.services.portfolio_db import init_db, upsert_margin, get_conn
    init_db(path)
    with get_conn(path) as conn:
        portfolio_daily.record(conn, user_id, m.broker, "", "", m.currency, 0, None)
        upsert_margin(conn, broker=m.broker, category=m.category,
                      currency=m.currency, amount=m.amount, user_id=user_id)
        conn.commit()
    return {"ok": True}


@router.get("/fx-rates")
def get_fx_rates():
    """Get live FX rates (with DB fallback)."""
    path = _require_db()
    from backend.services.portfolio_prices import get_fx_rates as _get_fx
    return _get_fx(db_path=path)


@router.get("/prices/{ticker}")
def get_price(ticker: str):
    """Fetch live price for a single ticker."""
    from backend.services.portfolio_prices import fetch_price, get_previous_close
    price, currency = fetch_price(ticker)
    prev_close = get_previous_close(ticker)
    if price is None:
        raise HTTPException(status_code=404, detail=f"No price for {ticker}")
    return {"ticker": ticker, "price": price, "currency": currency, "prev_close": prev_close}


@router.get("/holdings")
def get_enriched_holdings(user_id: str = Depends(get_current_user), background_tasks: BackgroundTasks = None):
    """Get positions enriched with live prices, P&L, daily/YTD returns.

    This is the main data endpoint for the portfolio dashboard — combines
    positions + prices + FX + YTD baselines into a single response.
    """
    path = _require_db()
    from backend.services.portfolio_db import init_db, get_conn, get_dcf_valuations
    from backend.services.portfolio_prices import get_fx_rates as _get_fx, refresh_all_prices
    from backend.services.portfolio_holdings import build_holdings
    from contextlib import closing

    init_db(path)

    # Load positions
    positions = _query(path, "SELECT * FROM positions WHERE status='open' AND user_id=? ORDER BY market, broker, name", (user_id,))
    has_records = bool(positions)
    if not positions:
        has_records = any(_query(path, f"SELECT 1 FROM {table} WHERE user_id=? AND {condition} LIMIT 1", (user_id,))
            for table, condition in (("cash_balances", "balance!=0"), ("margin_balances", "amount!=0"),
                                     ("closed_trades", "1"), ("daily_snapshots", "1"), ("deposit_history", "1")))
    if not has_records:
        return {"holdings": [], "cash": [], "fx": _get_fx(db_path=path), "summary": {"has_records": False}}

    from backend.services.portfolio_fmp import fetch_all_industries
    all_tickers = list(dict.fromkeys(p["ticker"] for p in positions))
    industry_map = {
        ticker: {"sector": sector or "", "industry": industry or ""}
        for ticker, (sector, industry) in fetch_all_industries(
            all_tickers, db_path=path, background=background_tasks).items()
    }

    # Load DCF valuations from ValueScope DB
    dcf_map = get_dcf_valuations()

    # Get FX rates
    fx = _get_fx(db_path=path)

    day = book_day()
    with closing(get_conn(path)) as conn:
        fills = portfolio_daily.executions(conn, user_id, day.isoformat())
        quotes = refresh_all_prices(db_path=path, tickers=all_tickers + [tk for tk, _ in fills])
        # No network calls while the book is locked. Reject edits made during pricing.
        with conn:
            conn.execute("BEGIN")
            current = [dict(r) for r in conn.execute("SELECT * FROM positions WHERE status='open' "
                       "AND user_id=? ORDER BY market, broker, name", (user_id,))]
            if (current != positions or day != book_day()
                    or fills != portfolio_daily.executions(conn, user_id, day.isoformat())):
                raise HTTPException(409, "记账日或持仓已变更，请重新刷新")
            return build_holdings(conn, user_id, day, positions, fills, quotes, fx, industry_map, dcf_map)


@router.get("/snapshots")
def list_snapshots(limit: int = Query(90, ge=1, le=SNAPSHOT_MAX), user_id: str = Depends(get_current_user)):
    """Get daily snapshots (most recent first)."""
    path = _require_db()
    rows = _query(path, "SELECT * FROM daily_snapshots WHERE user_id=? ORDER BY date DESC LIMIT ?", (user_id, limit))
    for row in rows:
        row["priced_on"] = priced_on(row["date"], row.get("priced_on"))
    return rows


@router.get("/nav-history")
def get_nav_history(user_id: str = Depends(get_current_user)):
    """Get NAV history for performance charting."""
    path = _require_db()
    return _query(path, "SELECT * FROM nav_history WHERE user_id=? ORDER BY date", (user_id,))


@router.get("/benchmarks")
def get_benchmarks(start: str = "2024-01-01", as_of: date | None = None):
    """Optional NAV pricing date adds market-specific delays outside the shared price cache."""
    series = portfolio_benchmarks.get_benchmarks(start)
    if as_of is None:
        return series
    return {"series": series, "delays": portfolio_benchmarks.benchmark_delays(series, as_of)}


@router.get("/fx-impact")
def get_fx_impact(user_id: str = Depends(get_current_user)):
    """FX contribution over the current book's official closes."""
    return portfolio_benchmarks.get_fx_impact(_require_db(), user_id)


@router.get("/risk")
def get_risk(user_id: str = Depends(get_current_user)):
    """Leverage & margin stress view for a levered personal fund.

    Marks positions at cached live prices (cost fallback), takes signed
    cash by account/currency (negative = in-broker financing) plus
    margin_balances liabilities, and rakes the book over an equity-shock ×
    FX-shock grid. Coverage ratio = (broker MV + positive cash) / financing
    — the 维持担保比例 convention. Brokers' true maintenance requirements
    are position-specific, so thresholds are indicative, not exact.
    """
    path = _require_db()
    from backend.services.portfolio_db import get_conn
    from backend.services.portfolio_prices import get_fx_rates, refresh_all_prices
    from backend.services.portfolio_risk import stress
    fx = get_fx_rates(db_path=path)
    with get_conn(path) as conn:
        conn.execute("BEGIN")
        pos_rows = conn.execute(
            "SELECT ticker, broker, currency, quantity, cost_price FROM positions "
            "WHERE status='open' AND user_id=? AND quantity > 0", (user_id,)).fetchall()
        cash_rows = conn.execute(
            "SELECT account, currency, balance FROM cash_balances WHERE user_id=?",
            (user_id,)).fetchall()
        margin_rows = conn.execute(
            "SELECT category, currency, amount FROM margin_balances WHERE user_id=?",
            (user_id,)).fetchall()

    quotes = refresh_all_prices(db_path=path, tickers=[p["ticker"] for p in pos_rows])
    marks = [portfolio_marks.mark(row, quotes) for row in pos_rows]
    positions = []
    for row, mark in zip(pos_rows, marks):
        price = mark["price"] if mark["price"] is not None else row["cost_price"]
        positions.append({"broker": row["broker"], "ccy": row["currency"],
                          "mv": row["quantity"] * price * required_rate(fx, row["currency"])})
    return {**stress(positions, cash_rows, margin_rows, fx), **portfolio_marks.quality(marks, fx)}


@router.get("/ibkr-recon")
def ibkr_recon(user_id: str = Depends(get_current_user)):
    """IBKR Flex reconciliation (review-only). {} when not configured.

    Env-gated single-owner feature: the Flex token lives in backend/.env,
    so this only activates on deployments whose owner configured it.
    """
    from backend.services import ibkr_flex
    if not ibkr_flex.enabled():
        return {}
    path = _require_db()
    from backend.services.portfolio_db import get_conn
    try:
        with get_conn(path) as conn:
            res = ibkr_flex.reconcile(conn, user_id=user_id)
        return res or ibkr_flex.failure_details()
    except Exception as e:
        logger.warning("IBKR reconciliation failed (%s)", type(e).__name__)
        return {"unavailable": True, "reason": "local_error"}


class ConfirmedAdd(BaseModel):
    before: FiniteFloat = Field(gt=0)
    after: FiniteFloat = Field(gt=0)
    cost: FiniteFloat
    average: FiniteFloat = Field(gt=0)
    currency: str
    broker: str
    account: str
    report_date: str


class IbkrReconApplyItem(BaseModel):
    kind: str
    ticker: str
    confirmed_add: Optional[ConfirmedAdd] = None
    confirmed_cost: Optional[FiniteFloat] = Field(default=None, gt=0)


class IbkrReconApplyRequest(BaseModel):
    revision: str = Field(min_length=64, max_length=64)
    items: list[IbkrReconApplyItem]


@router.post("/ibkr-recon/apply")
def ibkr_recon_apply(req: IbkrReconApplyRequest,
                     user_id: str = Depends(get_current_user)):
    """Recheck the report before applying. An explicit post-buy average is
    allowed only for a single unmatched increase, without changing cash."""
    from backend.services import ibkr_flex
    if not ibkr_flex.enabled():
        raise HTTPException(status_code=400, detail="IBKR Flex not configured")
    path = _require_db()
    ledger.init_db(path)
    with ledger.get_conn(path) as conn:
        res = ibkr_flex.apply_diffs(
            conn, [i.model_dump(exclude_none=True) for i in req.items], user_id=user_id, revision=req.revision)
    if res["applied"]:
        logger.info("IBKR reconciliation applied %d items", len(res["applied"]))
    return res


@router.post("/ibkr-recon/ignore")
def ibkr_recon_ignore(req: IbkrReconApplyRequest,
                      user_id: str = Depends(get_current_user)):
    """Whitelist known intentional diffs (e.g. transfer-in cost conventions).

    Pinned to both sides' current values — if tracker or IBKR moves, the
    diff reappears in the banner.
    """
    from backend.services import ibkr_flex
    if not ibkr_flex.enabled():
        raise HTTPException(status_code=400, detail="IBKR Flex not configured")
    path = _require_db()
    with ledger.get_conn(path) as conn:
        res = ibkr_flex.ignore_diffs(
            conn, [i.model_dump(exclude_none=True) for i in req.items], user_id=user_id, revision=req.revision)
    return res


@router.get("/dividends")
def list_dividends(user_id: str = Depends(get_current_user)):
    """Dividend ledger (broker-reported cash transactions) + per-ticker net.

    net = dividends + payments-in-lieu − withholding tax, converted to CNY
    at current rates (amounts are small relative to NAV; historical-rate
    precision isn't worth the bookkeeping).
    """
    path = _require_db()
    from backend.services.portfolio_db import get_conn
    from backend.services.ibkr_flex import _ensure_dividend_table
    from backend.services.portfolio_prices import get_fx_rates as _get_fx
    fx = _get_fx(db_path=path)
    with get_conn(path) as conn:
        _ensure_dividend_table(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT ticker, type, currency, amount, date, description, account "
            "FROM dividend_log WHERE user_id=? ORDER BY date DESC, id DESC",
            (user_id,))]
    by_ticker: dict[str, dict] = {}
    for r in rows:
        tk = r["ticker"] or "(cash)"
        g = by_ticker.setdefault(tk, {"net_native": 0.0, "currency": r["currency"], "net_cny": 0.0})
        g["net_native"] += r["amount"]
        g["net_cny"] += r["amount"] * required_rate(fx, r["currency"])
    for g in by_ticker.values():
        g["net_native"] = round(g["net_native"], 2)
        g["net_cny"] = round(g["net_cny"], 2)
    return {"rows": rows, "by_ticker": by_ticker}


@router.delete("/ibkr-recon/ignore")
def ibkr_recon_clear_ignores(user_id: str = Depends(get_current_user)):
    """Clear the whitelist — every ignored diff shows again."""
    from backend.services import ibkr_flex
    path = _require_db()
    from backend.services.portfolio_db import get_conn
    with get_conn(path) as conn:
        with conn:
            n = ibkr_flex.clear_ignores(conn, user_id=user_id)
    return {"cleared": n}


@router.post("/snapshot")
def record_snapshot(user_id: str = Depends(get_current_user)):
    """Day-0 snapshot: run the user's snapshot immediately after onboarding
    so the NAV curve starts today instead of tomorrow morning. Idempotent —
    daily_snapshots is INSERT OR IGNORE on (date, user_id)."""
    path = _require_db()
    from backend.services.portfolio_snapshot import take_snapshot
    try:
        with ledger.bind_portfolio(path):
            res = take_snapshot(user_id=user_id, force=True)
        return {"ok": res is not None, "snapshot": res}
    except Exception as e:
        logger.warning("Day-0 snapshot failed for %s: %s", user_id, e)
        raise HTTPException(status_code=502, detail="Snapshot failed, will retry at the daily schedule")


# ── Import / Export ─────────────────────────────────────

_TEMPLATES = {
    "positions": {
        "headers": ["ticker", "name", "market", "broker", "currency", "quantity", "cost_price"],
        "rows": [
            ["600809.SS", "山西汾酒", "A股", "中信", "CNY", "200", "162.85"],
            ["GOOGL", "谷歌", "美股", "富途", "USD", "15", "635.1"],
        ],
        "filename": "positions_template.csv",
    },
    "cash": {
        "headers": ["account", "currency", "balance"],
        "rows": [
            ["中信", "CNY", "8057"],
            ["招商银行", "CNY", "9569"],
        ],
        "filename": "cash_template.csv",
    },
    "portfolio": {
        "headers": ["ticker", "name", "market", "broker", "currency", "quantity", "cost_price", "cash_balance"],
        "rows": [
            ["600809.SS", "山西汾酒", "A股", "中信", "CNY", "200", "162.85", ""],
            ["GOOGL", "谷歌", "美股", "富途", "USD", "15", "635.1", ""],
            ["", "", "", "中信", "CNY", "", "", "8057"],
            ["", "", "", "富途", "HKD", "", "", "35000"],
        ],
        "filename": "portfolio_template.csv",
    },
}


@router.get("/import-template/{template_type}")
def download_import_template(template_type: str):
    """Download a CSV template with headers and example rows."""
    if template_type not in _TEMPLATES:
        raise HTTPException(status_code=400, detail=f"Unknown template type: {template_type}. Use: {list(_TEMPLATES)}")
    tpl = _TEMPLATES[template_type]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(tpl["headers"])
    for row in tpl["rows"]:
        writer.writerow(row)
    # Encode with BOM for Excel compatibility
    content = buf.getvalue().encode("utf-8-sig")
    return StreamingResponse(
        io.BytesIO(content),
        media_type="text/csv; charset=utf-8-sig",
        headers={"Content-Disposition": f'attachment; filename="{tpl["filename"]}"'},
    )


@router.post("/import")
async def import_csv(file: UploadFile = File(...), user_id: str = Depends(get_current_user)):
    """Import positions or cash from a CSV file upload."""
    path = _require_db()
    from backend.services.portfolio_db import (
        init_db, get_conn, upsert_position, upsert_cash, upsert_account_setting,
    )
    init_db(path)

    # Read and decode file content (handle BOM)
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="Empty or invalid CSV file")

    # Normalize headers (strip whitespace)
    headers = [h.strip().lower() for h in reader.fieldnames]

    # Detect type: mixed (has both ticker and cash_balance), positions-only, or cash-only
    has_ticker_col = "ticker" in headers
    has_cash_balance_col = "cash_balance" in headers
    has_account_col = "account" in headers

    if has_ticker_col:
        csv_type = "mixed" if has_cash_balance_col else "positions"
    elif has_account_col:
        csv_type = "cash"
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot detect CSV type from headers: {reader.fieldnames}. "
                   "Must have 'ticker' column (positions/mixed) or 'account' column (cash).",
        )

    imported_positions = 0
    imported_cash = 0
    accounts_created: list[str] = []
    errors: list[str] = []

    with get_conn(path) as conn:
        # Collect existing brokers/accounts
        existing_brokers = {
            r[0] for r in conn.execute("SELECT broker FROM account_settings WHERE user_id=?", (user_id,)).fetchall()
        }
        existing_cash_accounts = {
            r[0] for r in conn.execute("SELECT DISTINCT account FROM cash_balances WHERE user_id=?", (user_id,)).fetchall()
        }

        for i, raw_row in enumerate(reader, start=2):
            row = {k.strip().lower(): (v.strip() if v else "") for k, v in raw_row.items()}
            try:
                ticker = row.get("ticker", "").strip()
                cash_balance_str = row.get("cash_balance", "").strip()

                if csv_type == "cash":
                    # Pure cash CSV (account, currency, balance)
                    account = row["account"]
                    currency = row.get("currency", "CNY")
                    balance = float(row.get("balance", 0))
                    if not account:
                        errors.append(f"Row {i}: account is required")
                        continue
                    upsert_cash(conn, account=account, currency=currency, balance=balance, user_id=user_id)
                    imported_cash += 1

                elif ticker:
                    # Position row (has ticker)
                    name = row.get("name", "")
                    market = row.get("market", "")
                    broker = row.get("broker", "")
                    currency = row.get("currency", "CNY")
                    quantity = float(row.get("quantity", 0))
                    cost_price = float(row.get("cost_price", 0))

                    if not broker:
                        errors.append(f"Row {i}: broker is required for position rows")
                        continue

                    # Auto-create account_settings for new brokers
                    if broker not in existing_brokers:
                        upsert_account_setting(conn, broker=broker, capital_mode="cost", user_id=user_id)
                        existing_brokers.add(broker)
                        accounts_created.append(broker)

                    # Auto-create cash row for new broker (balance 0)
                    if broker not in existing_cash_accounts:
                        upsert_cash(conn, account=broker, currency="CNY", balance=0, user_id=user_id)
                        existing_cash_accounts.add(broker)

                    upsert_position(
                        conn, ticker=ticker, name=name, market=market,
                        broker=broker, currency=currency,
                        quantity=quantity, cost_price=cost_price, user_id=user_id,
                    )
                    imported_positions += 1

                elif cash_balance_str and csv_type == "mixed":
                    # Cash row in mixed CSV (ticker is empty, cash_balance has value)
                    account = row.get("broker", "")
                    currency = row.get("currency", "CNY")
                    balance = float(cash_balance_str)
                    if not account:
                        errors.append(f"Row {i}: broker is required for cash rows")
                        continue
                    upsert_cash(conn, account=account, currency=currency, balance=balance, user_id=user_id)
                    existing_cash_accounts.add(account)
                    imported_cash += 1

                else:
                    # Skip empty rows silently
                    pass

            except (ValueError, KeyError) as exc:
                errors.append(f"Row {i}: {exc}")

        if imported_positions or imported_cash:
            portfolio_daily.record(conn, user_id, "", "", "", "", 0, None)
        conn.commit()

    # Detect similar broker names that might be duplicates
    warnings: list[str] = []
    all_brokers = list(existing_brokers)
    for i, a in enumerate(all_brokers):
        for b in all_brokers[i + 1:]:
            if a == b:
                continue
            # Check if one contains the other (e.g. "中信" vs "中信证券")
            if a in b or b in a:
                warnings.append(f"账户名 \"{a}\" 和 \"{b}\" 相似，是否为同一账户？如有误请在「设置」中统一。"
                                f" / Similar accounts \"{a}\" and \"{b}\" — same broker? Fix in Settings if needed.")

    imported = imported_positions + imported_cash
    result_type = "positions" if imported_cash == 0 else ("cash" if imported_positions == 0 else "mixed")
    return {
        "ok": True,
        "type": result_type,
        "imported": imported,
        "imported_positions": imported_positions,
        "imported_cash": imported_cash,
        "accounts_created": accounts_created,
        "errors": errors,
        "warnings": warnings,
    }


@router.get("/export")
def export_all(user_id: str = Depends(get_current_user)):
    """Export all portfolio data as JSON backup."""
    path = _require_db()
    return {
        "positions": _query(path, "SELECT * FROM positions WHERE user_id=? ORDER BY market, broker, name", (user_id,)),
        "cash_balances": _query(path, "SELECT * FROM cash_balances WHERE user_id=? ORDER BY account", (user_id,)),
        "account_settings": _query(path, "SELECT * FROM account_settings WHERE user_id=? ORDER BY broker", (user_id,)),
        "closed_trades": _query(path, "SELECT * FROM closed_trades WHERE user_id=? ORDER BY market, name", (user_id,)),
    }


@router.get("/export-excel")
def export_excel(user_id: str = Depends(get_current_user)):
    """Export portfolio data as a formatted Excel workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, numbers

    path = _require_db()

    positions = _query(path, """
        SELECT ticker, name, market, broker, currency, quantity, cost_price, status
        FROM positions WHERE user_id=? ORDER BY market, broker, name
    """, (user_id,))
    cash = _query(path, """
        SELECT account, currency, balance
        FROM cash_balances WHERE user_id=? ORDER BY account
    """, (user_id,))
    closed = _query(path, """
        SELECT ticker, name, market, broker, currency, quantity, cost_price,
               close_price, realized_pnl, realized_pnl_cny, close_date, notes
        FROM closed_trades WHERE user_id=? ORDER BY close_date DESC
    """, (user_id,))
    acct = _query(path, """
        SELECT broker, capital_mode, deposit_cny, deposit_fx, notes
        FROM account_settings WHERE user_id=? ORDER BY broker
    """, (user_id,))

    wb = Workbook()
    header_font = Font(bold=True, size=11)
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_text = Font(bold=True, color="FFFFFF", size=11)
    wrap = Alignment(wrap_text=True, vertical="top")

    def _write_sheet(ws, title, headers, rows):
        ws.title = title
        ws.append(headers)
        for cell in ws[1]:
            cell.font = header_text
            cell.fill = header_fill
        for row in rows:
            ws.append([row.get(h) for h in headers])
        # Auto-fit columns
        for col_cells in ws.columns:
            col_letter = col_cells[0].column_letter
            max_len = max((len(str(c.value or "")) for c in col_cells), default=8)
            ws.column_dimensions[col_letter].width = min(max_len + 3, 30)
        # Format numbers
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, float):
                    cell.number_format = '#,##0.00'

    # Sheet 1: Holdings
    h_headers = ["ticker", "name", "market", "broker", "currency", "quantity", "cost_price", "status"]
    _write_sheet(wb.active, "Holdings", h_headers, positions)

    # Sheet 2: Cash
    ws_cash = wb.create_sheet()
    _write_sheet(ws_cash, "Cash", ["account", "currency", "balance"], cash)

    # Sheet 3: Closed Trades
    ws_closed = wb.create_sheet()
    ct_headers = ["ticker", "name", "market", "broker", "currency", "quantity",
                  "cost_price", "close_price", "realized_pnl", "realized_pnl_cny", "close_date", "notes"]
    _write_sheet(ws_closed, "Closed Trades", ct_headers, closed)

    # Sheet 4: Account Settings
    ws_acct = wb.create_sheet()
    _write_sheet(ws_acct, "Accounts", ["broker", "capital_mode", "deposit_cny", "deposit_fx", "notes"], acct)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    today = book_day().isoformat()
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="Portfolio_{today}.xlsx"'},
    )


# ── Portfolio Event Feeds ──────────────────────────────────

@router.get("/news")
def portfolio_news(apikey: str = "", user_id: str = Depends(get_current_user),
                      provider_key: Annotated[str, Header(alias="X-FMP-Key")] = ""):
    return portfolio_events.fetch("news", _require_db(), user_id, provider_key or apikey)


@router.get("/earnings-calendar")
def portfolio_earnings(apikey: str = "", user_id: str = Depends(get_current_user),
                      provider_key: Annotated[str, Header(alias="X-FMP-Key")] = ""):
    return portfolio_events.fetch("earnings", _require_db(), user_id, provider_key or apikey)


@router.get("/rating-changes")
def portfolio_ratings(apikey: str = "", user_id: str = Depends(get_current_user),
                      provider_key: Annotated[str, Header(alias="X-FMP-Key")] = ""):
    return portfolio_events.fetch("ratings", _require_db(), user_id, provider_key or apikey)
