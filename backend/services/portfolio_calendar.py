"""Portfolio convention: Beijing morning snapshots settle the previous session.
Keep snapshot keys (capture dates) unchanged. Compare economics by pricing day.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")


def now_cn():
    return datetime.now(CN)


def book_day():
    # US regular hours run into the next Beijing morning. At winter close
    # Jan 1 06:00 Beijing, the Dec 31 US session has just ended.
    return (now_cn() - timedelta(hours=6)).date()


def opening_day(year):
    day = date(year, 1, 1) - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def priced_on(captured: str, explicit=None):
    return explicit or (date.fromisoformat(captured) - timedelta(days=1)).isoformat()
