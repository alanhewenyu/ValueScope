"""Exchange-local pricing dates only. Never shift an already priced NAV to New York."""
from datetime import date, timedelta
from math import isfinite

_MARKETS = {"Nasdaq 100": "US", "S&P 500": "US", "Hang Seng": "HK", "CSI 300": "CN"}
_DAY = timedelta(days=1)

# Full weekday closures (MMDD). Refresh when exchanges publish their next year.
# US: NYSE Group holiday calendars, Nasdaq equity alerts (including 2025-01-09).
# HK: SEHK CT/079/23, CT/063/24, CT/075/25, CT/077/26 and 2024-09-06 typhoon.
# CN: https://www.sse.com.cn/disclosure/dealinstruc/closed/ (no makeup weekends).
_CLOSED = {
    "US": {
        2024: "0101 0115 0219 0329 0527 0619 0704 0902 1128 1225",
        2025: "0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225",
        2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
        2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224",
        2028: "0117 0221 0414 0529 0619 0704 0904 1123 1225",
    },
    "HK": {
        2024: "0101 0212 0213 0329 0401 0404 0501 0515 0610 0701 0906 0918 1001 1011 1225 1226",
        2025: "0101 0129 0130 0131 0404 0418 0421 0501 0505 0701 1001 1007 1029 1225 1226",
        2026: "0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225",
        2027: "0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227",
    },
    "CN": {
        2024: "0101 0209 0212 0213 0214 0215 0216 0404 0405 0501 0502 0503 0610 0916 0917 1001 1002 1003 1004 1007",
        2025: "0101 0128 0129 0130 0131 0203 0204 0404 0501 0502 0505 0602 1001 1002 1003 1006 1007 1008",
        2026: "0101 0102 0216 0217 0218 0219 0220 0223 0406 0501 0504 0505 0619 0925 1001 1002 1005 1006 1007",
        2027: "0101 0205 0208 0209 0210 0211 0212 0405 0503 0504 0505 0609 0915 1001 1004 1005 1006 1007",
    },
}
_HOLIDAYS = {
    market: {date(year, int(d[:2]), int(d[2:])) for year, days in calendar.items() for d in days.split()}
    for market, calendar in _CLOSED.items()
}

# Half sessions still require a close. Only US metadata uses an intraday cutoff.
_US_EARLY = {
    "2024-07-03", "2024-11-29", "2024-12-24", "2025-07-03", "2025-11-28", "2025-12-24",
    "2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24",
}


def us_close_hour(day):
    return 13 if day.isoformat() in _US_EARLY else 16


def _session(market, day):
    # Unknown years retain weekday checks instead of assuming an outage is a holiday.
    return day.weekday() < 5 and day not in _HOLIDAYS[market]


def session_targets(through):
    """The last required close on or before an official pricing date."""
    targets = {}
    for name, market in _MARKETS.items():
        day = through
        while not _session(market, day):
            day -= _DAY
        targets[name] = day.isoformat()
    return targets


def session_delays(series, through):
    """Count trailing missed sessions only. Do not fill gaps or change price series."""
    delays = {}
    for name, expected in session_targets(through).items():
        market = _MARKETS[name]
        last = next((r["date"] for r in reversed(series.get(name, []))
                     if r["date"] <= expected and isfinite(r["close"]) and r["close"] > 0
                     and _session(market, date.fromisoformat(r["date"]))), None)
        if not last or last == expected:
            continue  # No usable history is handled separately by the comparison.
        day = date.fromisoformat(expected)
        prior = date.fromisoformat(last)
        count = 0
        while day > prior:
            count += _session(market, day)
            day -= _DAY
        delays[name] = {"last": last, "expected": expected, "sessions": count}
    return delays
