"""Read-only annual performance, using the same close for both sides of a rollover."""
from datetime import date
from math import isfinite
from typing import NamedTuple

from .portfolio_calendar import close_day, opening_day, priced_on


class OpeningClose(NamedTuple):
    day: str
    assets: float
    nav: float
    prices: dict


def idle_opening(conn, user_id, day, positions):
    """Carry the official opening only across New Year and adjacent weekends.

    A prior-year statement can be posted after the close. Its posting date
    alone is not a current-year trade. Leave account balances untouched.
    """
    if day.month != 1 or day.day > 3 or not positions:
        return None
    start = opening_day(day.year)
    if close_day(day, "US") != start:
        return None
    key = start.isoformat()
    row = conn.execute(
        "SELECT date,priced_on,net_assets,unit_nav,units FROM daily_snapshots "
        "WHERE user_id=? ORDER BY date DESC LIMIT 1", (user_id,)).fetchone()
    if not row or priced_on(row[0], row[1]) != key or not all(
            v and isfinite(v) and v > 0 for v in row[2:]):
        return None
    if any(conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND {condition} LIMIT 1",
                        (user_id, key)).fetchone() for table, condition in (
            ("portfolio_activity", "day>?"),
            ("closed_trades", "close_date>?"),
            ("deposit_history", "(deposit_date>? OR (deposit_date!='' AND unitized_on IS NULL))"),
            ("margin_balances", "date(updated_at,'utc','+2 hours')>?"))):
        return None
    marks = {(t, b): (price, currency, qty) for t, b, price, currency, qty in conn.execute(
        "SELECT ticker,broker,price,currency,quantity FROM ytd_baseline_prices "
        "WHERE user_id=? AND year=? AND date=?", (user_id, day.year, key))}
    if len(marks) != len(positions):
        return None
    for p in positions:
        mark = marks.get((p["ticker"], p["broker"]))
        if (not mark or mark[1:] != (p["currency"], p["quantity"])
                or not isfinite(mark[0]) or mark[0] <= 0):
            return None
    return OpeningClose(key, row[2], row[3], {k: v[0] for k, v in marks.items()})


def _dietz(base, end, assets, flows, closing_capture):
    """Assign a flow to the first snapshot including it, weight by economic date."""
    start, capture, opening_assets = base[:3]
    days = max((end - date.fromisoformat(start)).days, 1)
    net_flow = weighted = 0.0
    for day, amount, posted in flows:
        if day > end.isoformat() or (posted and posted <= capture):
            continue
        if closing_capture and (not posted or posted > closing_capture):
            continue
        try:
            weight = min(1.0, max(0.0, (end - date.fromisoformat(day)).days / days))
        except ValueError:
            weight = 0.5  # existing treatment of legacy records
        net_flow += amount
        weighted += amount * weight
    pnl = assets - opening_assets - net_flow
    denominator = opening_assets + weighted
    return round(pnl, 2), round(pnl / denominator * 100, 2) if denominator > 0 else None


def annual_records(conn, user_id, today, live_assets, live_nav):
    """Newest first. Closed periods never read live marks or pending cash flows."""
    closes = {}
    for capture, pricing, assets, capital, nav, units in conn.execute(
            "SELECT date,priced_on,net_assets,capital,unit_nav,units FROM daily_snapshots "
            "WHERE user_id=? AND net_assets IS NOT NULL ORDER BY date", (user_id,)):
        day = priced_on(capture, pricing)
        if day > today.isoformat():
            continue
        # Preserve the dashboard's pre-unitization NAV/capital splice.
        value = nav if nav and nav > 0 else assets / capital if capital and capital > 0 else None
        if value and value > 0:
            closes[day] = (day, capture, assets, value, bool(units and units > 0 and nav and nav > 0))
    observations = sorted(closes.values())
    first_unit = next((row[0] for row in observations if row[4]), None)
    flows = conn.execute(
        "SELECT deposit_date,amount_cny,unitized_on FROM deposit_history "
        "WHERE user_id=? AND deposit_date!='' AND deposit_date<=?", (user_id, today.isoformat())
    ).fetchall()
    result = []
    first_year = int(first_unit[:4]) if first_unit else today.year
    for year in range(today.year, first_year - 1, -1):
        current = year == today.year
        start = opening_day(year).isoformat()
        end = today if current else opening_day(year + 1)
        window = [row for row in observations if start <= row[0] <= end.isoformat()]
        # An opening close alone is not a performance record for the preceding year.
        if not current and not any(row[4] and row[0] < end.isoformat() for row in window):
            continue
        base = next((row for row in window if row[4]), None)
        gap = bool(first_unit and first_unit < start and (not base or base[0] != start))
        opening = window[0] if window and not gap else None
        last = closes.get(end.isoformat())
        assets, nav = (live_assets, live_nav) if current else (
            (last[2], last[3]) if last and last[4] else (None, None))
        status = "live" if current else "closed"
        if gap or not base:
            status = "missing_open"
        elif assets is None or nav is None:
            status = "unavailable" if current else "missing_close"
        pnl = dietz = twr = None
        if status in ("live", "closed"):
            pnl, dietz = _dietz(base, end, assets, flows, None if current else last[1])
            twr = round((nav / opening[3] - 1) * 100, 8)
        result.append({
            "year": year, "status": status, "year_gap": gap,
            "start": opening[0] if opening else None, "end": end.isoformat(),
            "dietz_start": base[0] if base and not gap else None,
            "dietz_capture": base[1] if base and not gap else None,
            "opening_nav": opening[3] if opening else None, "closing_nav": nav,
            "net_assets": round(assets, 2) if assets is not None else None,
            "twr": twr, "net_pnl": pnl, "dietz": dietz,
        })
    return result
