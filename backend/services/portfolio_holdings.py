"""Compute live metrics from one ledger transaction and a single quote batch."""
import sqlite3
from backend.services import portfolio_daily, portfolio_marks
from backend.services.portfolio_calendar import opening_day, priced_on
from backend.services.portfolio_db import get_ytd_baselines, compute_capital
from backend.services.portfolio_fx import required_rate
from backend.services.ytd_calc import held_ytd
from backend.services.portfolio_risk import stress


def build_holdings(conn, user_id, today, positions, fills, quotes, fx, industry_map, dcf_map):
    def rows(sql, params=()):
        return [dict(r) for r in conn.execute(sql, params)]

    current_year = today.year
    ytd_baselines = get_ytd_baselines(conn, current_year, user_id=user_id)
    # Per-broker cost convention. 'average' brokers (e.g. Interactive Brokers)
    # keep the true weighted-average cost on a partial sell — realized P&L is
    # booked in closed_trades — so their stocks get fund-style YTD attribution.
    # 'diluted' (default) re-averages cost on sell to absorb realized gains.
    broker_cost_method = {
        r['broker']: (r['cost_method'] or 'diluted')
        for r in rows("SELECT broker, cost_method FROM account_settings WHERE user_id=?", (user_id,))
    }

    missing = 0

    # Enrich each position
    holdings = []
    total_equity_cny = 0
    total_cost_cny = 0
    total_pnl_cny = 0
    total_daily_pnl_cny = 0
    daily_covered = 0
    total_ytd_pnl_cny = 0

    # Lifetime per-position extras for the Total Return column:
    # realized P&L (closed_trades) + net dividends (dividend_log, Flex-fed).
    # Convention-safe by construction: diluted partial sells fold gains into
    # cost (no closed_trade row), and domestic dividends fold into diluted
    # cost (never in the ledger) — so nothing is double counted.
    realized_map: dict = {}
    for r in rows("SELECT ticker, broker, currency, realized_pnl, realized_pnl_cny "
                          "FROM closed_trades WHERE user_id=? AND ticker IS NOT NULL", (user_id,)):
        v = r['realized_pnl_cny']
        if v is None:
            v = (r['realized_pnl'] or 0) * required_rate(fx, r['currency'])
        k = (r['ticker'], r['broker'])
        realized_map[k] = realized_map.get(k, 0.0) + v
    div_map: dict = {}  # (ticker, account) -> net CNY
    try:
        for r in rows("SELECT ticker, account, currency, amount FROM dividend_log "
                              "WHERE user_id=? AND ticker != ''", (user_id,)):
            k = (r['ticker'], r['account'] or '')
            div_map[k] = div_map.get(k, 0.0) + r['amount'] * required_rate(fx, r['currency'])
    except sqlite3.OperationalError:
        pass  # ledger table appears with the first Flex sync

    for pos in positions:
        ticker = pos['ticker']
        qty = pos['quantity']
        cost = pos['cost_price']
        currency = pos['currency']
        rate = required_rate(fx, currency)

        mark = portfolio_marks.mark(pos, quotes)
        price_stale = mark["price_stale"]
        price = mark["price"] if mark["price"] is not None else cost

        mv = qty * price
        cost_total = qty * cost
        pnl = mv - cost_total
        pnl_pct = (pnl / cost_total * 100) if cost_total != 0 else 0
        mv_cny = mv * rate
        pnl_cny = pnl * rate

        trades = fills.pop((ticker, pos["broker"]), [])
        created = (pos.get("created_at") or "")[:10] == today.isoformat()
        daily_pnl = daily_pnl_pct = daily_pnl_cny = daily_base = None
        previous = portfolio_marks.reference(ticker, pos["market"], today)
        if not price_stale and (previous or trades or pos["market"] not in ("美股", "US")):
            daily_pnl, daily_base = portfolio_daily.attribution(
                qty, price, previous, trades, currency, cost if created else None)
            if daily_pnl is not None:
                daily_pnl_cny = daily_pnl * rate
                if daily_base > 0:
                    daily_pnl_pct = daily_pnl / daily_base * 100

        # YTD P&L for held shares only. Sold shares' YTD contribution is captured
        # in closed_trades (aggregated below).
        #
        # Stocks use the cost-adjustment convention: cost_price is re-averaged
        # after each partial sell to absorb realized gains, so `pnl - baseline_unrealized`
        # gives correct YTD.
        #
        # Average-cost instruments don't adjust cost on a partial sell: funds
        # (market='基金', industry standard) and stocks on 'average' brokers like
        # Interactive Brokers. For a partial sell the held YTD is just price drift
        # on remaining units: `(price - bp) × current_qty`. The sold units' realized
        # YTD contribution is locked at sell-time in a closed_trade and picked up by
        # the partial-close branch of the closed_trades aggregation below.
        # Adds (qty > b_qty) still use the standard formula since cost is then a
        # weighted average and the algebra works out.
        uses_avg_cost = (
            pos.get('market') == '基金'
            or broker_cost_method.get(pos.get('broker'), 'diluted') == 'average'
        )
        ytd_pnl = ytd_pnl_pct = ytd_pnl_cny = None
        bd = None
        if ytd_baselines:
            bd = (ytd_baselines.get((ticker, pos['broker']))
                  or ytd_baselines.get((ticker, '')))  # legacy broker-less row
        ytd_pnl = None if price_stale else held_ytd(price, cost, qty, bd, uses_avg_cost)
        if ytd_pnl is None:
            missing += 1
        if ytd_pnl is not None:
            # Mark-to-market base for retained shares, not historical cost.
            start_value = mv - ytd_pnl
            ytd_pnl_pct = ytd_pnl / start_value * 100 if start_value > 0 else None
            ytd_pnl_cny = ytd_pnl * rate
        # else: no baseline — ytd_pnl stays None (KPI YTD uses snapshot-based calculation)

        total_equity_cny += mv_cny
        total_cost_cny += cost_total * rate
        total_pnl_cny += pnl_cny
        if daily_pnl_cny is not None:
            total_daily_pnl_cny += daily_pnl_cny
            daily_covered += 1
        if ytd_pnl_cny is not None:
            total_ytd_pnl_cny += ytd_pnl_cny

        # Industry
        ind = industry_map.get(ticker, {})
        # DCF
        dcf_info = dcf_map.get(ticker)
        dcf_price = dcf_info['dcf_price'] if dcf_info else None
        mos_pct = None
        if not price_stale and dcf_price and dcf_price > 0:
            mos_pct = round((dcf_price - price) / dcf_price * 100, 2)

        # Total return = unrealized + lifetime realized + net dividends
        # (attribution's 累计 tab uses the same three-ledger arithmetic)
        realized_cny = realized_map.get((ticker, pos['broker']), 0.0)
        dividends_cny = sum(
            v for (dtk, acct), v in div_map.items()
            if dtk == ticker and (not acct or acct in (pos['broker'] or '')))
        total_return_cny = pnl_cny + realized_cny + dividends_cny
        cost_cny = cost_total * rate
        total_return_pct = (total_return_cny / cost_cny * 100) if cost_cny > 0 else None

        holdings.append({
            **pos,
            **mark,
            "daily_base_cny": daily_base * rate if daily_base is not None else None,
            "market_value": mv,
            "market_value_cny": mv_cny,
            "cost_total": cost_total,
            "pnl": pnl,
            "pnl_pct": round(pnl_pct, 2),
            "pnl_cny": pnl_cny,
            "realized_cny": round(realized_cny, 2),
            "dividends_cny": round(dividends_cny, 2),
            "total_return_cny": round(total_return_cny, 2),
            "total_return_pct": round(total_return_pct, 2) if total_return_pct is not None else None,
            "daily_pnl": daily_pnl,
            "daily_pnl_pct": round(daily_pnl_pct, 2) if daily_pnl_pct is not None else None,
            "daily_pnl_cny": daily_pnl_cny,
            "ytd_pnl": ytd_pnl,
            "ytd_pnl_pct": round(ytd_pnl_pct, 2) if ytd_pnl_pct is not None else None,
            "ytd_pnl_cny": ytd_pnl_cny,
            "sector": ind.get('sector', ''),
            "industry": ind.get('industry', ''),
            "dcf_price": dcf_price,
            "mos_pct": mos_pct,
            "weight": 0,  # filled below
        })

    # A full close no longer has a holding. It still contributes to daily totals.
    closed_daily = []
    for (ticker, broker), trades in fills.items():
        currency = trades[0]["currency"]
        rate = required_rate(fx, currency)
        mark = portfolio_marks.mark({"ticker": ticker, "currency": currency}, quotes)
        prev = None if mark["price_stale"] else portfolio_marks.reference(ticker, trades[0]["market"], today)
        pnl, base = portfolio_daily.attribution(0, 0, prev, trades, currency)
        value = pnl * rate if pnl is not None else None
        if value is not None:
            total_daily_pnl_cny += value
            daily_covered += 1
        closed_daily.append({"ticker": ticker, "broker": broker, "market": trades[0]["market"],
                             "market_value_cny": 0, "daily_pnl_cny": value,
                             "daily_base_cny": base * rate if base is not None else None})

    # Calculate weights
    for h in holdings:
        h["weight"] = round(h["market_value_cny"] / total_equity_cny * 100, 2) if total_equity_cny > 0 else 0

    # Render zero cash for missing pairs without creating ledger entries.
    cash_rows = rows("SELECT * FROM cash_balances WHERE user_id=? ORDER BY account", (user_id,))
    existing_pairs = {(r['account'], r['currency']) for r in cash_rows}
    # Collect all (broker, currency) pairs from positions
    needed_pairs = set()
    for pos in positions:
        needed_pairs.add((pos['broker'], pos['currency']))
    missing_pairs = needed_pairs - existing_pairs
    cash_rows.extend({"account": broker, "currency": currency, "balance": 0}
                     for broker, currency in sorted(missing_pairs))
    # IBKR-style: negative balances are margin loans, counted as leverage
    _cash_vals = [r['balance'] * required_rate(fx, r['currency']) for r in cash_rows if r['balance']]
    cash_cny = sum(v for v in _cash_vals if v >= 0)
    neg_cash_cny = sum(-v for v in _cash_vals if v < 0)

    # Margin / leverage (legacy in_house rows + negative cash + off-exchange)
    margin_rows = rows("SELECT * FROM margin_balances WHERE user_id=?", (user_id,))
    leverage_cny = neg_cash_cny + sum(r['amount'] * required_rate(fx, r['currency']) for r in margin_rows if r['amount'])

    total_assets = total_equity_cny + cash_cny
    net_assets = total_assets - leverage_cny

    # Compute capital using the proper deposit-mode formula
    capital = compute_capital(conn, fx, user_id=user_id)
    total_pnl_capital = net_assets - capital  # Total P&L = Net Assets - Capital

    # YTD realized P&L from closed trades (by market).
    # For fully-closed tickers: aggregate Σ realized_pnl across all this year's trades
    # for that ticker and subtract baseline_unrealized once. Robust to share-count
    # changes, partial-sell + cost-basis adjustments, and mid-year buy-then-sell.
    # For partial-closed tickers (still in positions): contribute the YTD-attributable
    # slice of the realized gain, i.e. (close_price − baseline_price) × qty × fx.
    # This locks the sold portion's YTD at sell-time (won't drift with current price)
    # and combines correctly with the fund's held formula (price - bp) × current_qty.
    # Falls back to stored realized_pnl_cny when close_price/qty are missing
    # (legacy records, e.g. Excel-imported partials).
    from collections import defaultdict
    ytd_start = f"{current_year}-01-01"
    open_pairs = {(p['ticker'], p['broker']) for p in positions}
    ytd_realized_by_market: dict[str, float] = {}
    ytd_realized_by_ticker = defaultdict(float)
    ytd_realized_total = 0.0

    def _baseline_for(tk: str, brk: str):
        return ytd_baselines.get((tk, brk)) or ytd_baselines.get((tk, ''))

    fc_groups: dict[tuple, dict] = defaultdict(
        lambda: {'realized_native': 0.0, 'market': 'Other', 'currency': 'CNY',
                 'locked_sum': 0.0, 'locked_all': True})

    for row in rows(
            "SELECT market, broker, ticker, currency, close_price, quantity, "
            "COALESCE(realized_pnl, 0) AS rpn, "
            "COALESCE(realized_pnl_cny, 0) AS rpl, "
            "ytd_pnl_cny_locked AS locked "
            "FROM closed_trades WHERE close_date BETWEEN ? AND ? AND user_id=?", (ytd_start, today.isoformat(), user_id)):
        ticker = row['ticker']
        mkt = row['market'] or 'Other'
        if ticker and (ticker, row['broker']) not in open_pairs:
            g = fc_groups[(ticker, row['broker'])]
            g['realized_native'] += row['rpn']
            g['market'] = mkt
            g['currency'] = row['currency']
            if row['locked'] is not None:
                g['locked_sum'] += row['locked']
            else:
                g['locked_all'] = False
        else:
            # Partial close: sold shares' YTD, locked at sell time.
            # Legacy rows (no locked value) fall back to computing from the
            # live baseline; last resort is the stored realized CNY.
            if row['locked'] is not None:
                contribution = row['locked']
            else:
                baseline = _baseline_for(ticker, row['broker']) if ticker else None
                close_price = row['close_price']
                qty_sold = row['quantity']
                if (baseline is not None and close_price is not None
                        and qty_sold is not None):
                    rate = required_rate(fx, row['currency'])
                    contribution = (close_price - baseline['price']) * qty_sold * rate
                else:
                    contribution = row['rpl']
            ytd_realized_by_market[mkt] = ytd_realized_by_market.get(mkt, 0) + contribution
            ytd_realized_by_ticker[ticker or mkt] += contribution
            ytd_realized_total += contribution

    # Fully-closed (ticker, broker) groups. When every trade carries a locked
    # value, sum those (each sale locked at its own time). Otherwise use the
    # aggregate formula Σ realized − baseline_unrealized, robust to partial
    # sells with cost re-averaging and mid-year buy-then-sell.
    for (ticker, brk), g in fc_groups.items():
        if g['locked_all']:
            contribution = g['locked_sum']
        else:
            rate = required_rate(fx, g["currency"])
            baseline = _baseline_for(ticker, brk)
            if (baseline is not None
                    and baseline.get('cost_price') is not None
                    and baseline.get('quantity') is not None):
                baseline_unrealized = (baseline['price'] - baseline['cost_price']) * baseline['quantity']
                contribution = (g['realized_native'] - baseline_unrealized) * rate
            else:
                contribution = g['realized_native'] * rate
        ytd_realized_by_ticker[ticker] += contribution
        ytd_realized_by_market[g['market']] = ytd_realized_by_market.get(g['market'], 0) + contribution
        ytd_realized_total += contribution

    total_ytd_pnl_cny += ytd_realized_total

    # Latest TWR unit NAV (official, from snapshots) + a live intraday
    # estimate: (live NAV − flows since the snapshot) / latest units.
    # The official series only advances at the daily snapshot; the estimate
    # is display-level convenience, like a fund's 盘中估值.
    unit_nav = None
    unit_nav_date = None
    unit_nav_est = None
    _r = conn.execute(
        "SELECT unit_nav, units, date, priced_on FROM daily_snapshots "
        "WHERE user_id=? AND unit_nav IS NOT NULL AND units > 0 "
        "ORDER BY date DESC LIMIT 1",
        (user_id,)).fetchone()
    if _r:
        from backend.services.portfolio_db import pending_flows
        unit_nav, _units, unit_nav_date = _r[0], _r[1], _r[2]
        # Flows still pending unitization (recorded after the snapshot,
        # or backdated) are already out of live NAV but not yet out of
        # units — add them back or a withdrawal reads as a loss
        _flows = sum(a for _i, a in pending_flows(conn, user_id, upto_date=today.isoformat()))
        unit_nav_est = (net_assets - _flows) / _units
    # YTD money-weighted return (Modified Dietz): P&L over time-weighted
    # invested capital — the professional "how much did MY money earn"
    # counterpart to the hero's TWR. Denominator = year-start NAV + each
    # flow weighted by its remaining fraction of the period.
    ytd_mwr = None
    ytd_mwr_start = None
    import datetime as _dt
    start = opening_day(current_year).isoformat()
    _r0 = conn.execute(
        "SELECT date, net_assets, COALESCE(priced_on,date(date,'-1 day')) AS pricing "
        "FROM daily_snapshots WHERE user_id=? AND net_assets IS NOT NULL AND units>0 "
        "AND COALESCE(priced_on,date(date,'-1 day')) BETWEEN ? AND ? ORDER BY date LIMIT 1",
        (user_id, start, today.isoformat())).fetchone()
    prior = conn.execute("SELECT 1 FROM daily_snapshots WHERE user_id=? AND COALESCE(priced_on,date(date,'-1 day'))<? AND units>0 LIMIT 1",
                         (user_id, start)).fetchone()
    gap = bool(prior and (not _r0 or _r0[2] != start))
    net_pnl = None
    if _r0 and _r0[1] and not gap:
        _d0 = _dt.date.fromisoformat(_r0[2])
        _nav0 = _r0[1]
        _today = today
        _total = max((_today - _d0).days, 1)
        # A late/backdated flow belongs to the first roll that actually
        # included it. Capture dates, not local timestamp strings, decide.
        _flows = conn.execute(
            "SELECT deposit_date, amount_cny FROM deposit_history WHERE user_id=? "
            "AND deposit_date!='' AND deposit_date<=? AND (unitized_on IS NULL OR unitized_on>?)",
            (user_id, today.isoformat(), _r0[0])).fetchall()
        _fsum = sum(f[1] for f in _flows)
        _wsum = 0.0
        for _fd, _amt in _flows:
            try:
                _w = max(0.0, min(1.0, (_today - _dt.date.fromisoformat(_fd)).days / _total))
            except ValueError:
                _w = 0.5
            _wsum += _amt * _w
        net_pnl = net_assets - _nav0 - _fsum
        _denom = _nav0 + _wsum
        if _denom > 0:
            ytd_mwr = net_pnl / _denom * 100
            ytd_mwr_start = _r0[2]
    quality = portfolio_marks.quality(holdings, fx)
    if quality["stale_price_count"]:
        # Do not describe a cost-price substitute as a live portfolio return.
        net_pnl = ytd_mwr = unit_nav_est = None
    summary = {
        "report_year": current_year, "has_records": True,
        "year_open_date": start if _r0 and _r0[2] == start else None,
        "year_gap": gap, **quality,
        "ytd_missing": missing,
        "ytd_net_pnl": round(net_pnl, 2) if net_pnl is not None else None,
        "unit_nav_priced_on": priced_on(_r[2], _r[3]) if _r else None,
        "unit_nav": round(unit_nav, 4) if unit_nav else None,
        "unit_nav_date": unit_nav_date,
        "unit_nav_est": round(unit_nav_est, 4) if unit_nav_est else None,
        "ytd_mwr": round(ytd_mwr, 2) if ytd_mwr is not None else None,
        "ytd_mwr_start": ytd_mwr_start,
        "ytd_mwr_capture": _r0[0] if _r0 and ytd_mwr_start else None,
        "equity_cny": round(total_equity_cny, 2),
        "cash_cny": round(cash_cny, 2),
        "leverage_cny": round(leverage_cny, 2),
        "total_assets": round(total_assets, 2),
        "net_assets": round(net_assets, 2),
        "capital": round(capital, 2),
        "total_pnl_cny": round(total_pnl_cny, 2),
        "total_pnl_capital": round(total_pnl_capital, 2),
        "total_cost_cny": round(total_cost_cny, 2),
        "total_pnl_pct": round(total_pnl_cny / total_cost_cny * 100, 2) if total_cost_cny != 0 else 0,
        "daily_pnl_cny": round(total_daily_pnl_cny, 2) if daily_covered else None,
        "daily_covered": daily_covered,
        "daily_missing": len(holdings) + len(closed_daily) - daily_covered,
        "ytd_pnl_cny": None if missing else round(total_ytd_pnl_cny, 2),
    }

    positions_cny = [{"broker": h["broker"], "ccy": h["currency"], "mv": h["market_value_cny"]} for h in holdings]
    return {
        "risk": {**stress(positions_cny, cash_rows, margin_rows, fx), **quality},
        "holdings": holdings, "daily_closed": closed_daily, "fx": fx, "cash": cash_rows, "summary": summary,
        "ytd_realized_by_ticker": {k: round(v, 2) for k, v in ytd_realized_by_ticker.items()},
        "ytd_realized_by_market": {k: round(v, 2) for k, v in ytd_realized_by_market.items()},
    }
