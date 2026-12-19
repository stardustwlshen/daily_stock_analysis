"""Use an exchange-published monthly calendar only beyond the bundled XSHG horizon."""
from calendar import monthrange
from datetime import date, timedelta

import exchange_calendars as xcals
import pandas as pd

from src.core.watchlist_data import get

URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList"


def exchange_month(first):
    month = first.strftime("%Y-%m")
    rows = get(URL, month=month)["data"]
    flags = {date.fromisoformat(r["jyrq"]): str(r["jybz"]) for r in rows}
    required = {first.replace(day=n) for n in range(1, monthrange(first.year, first.month)[1] + 1)}
    if (set(flags) != required or len(flags) != len(rows) or set(flags.values()) != {"0", "1"}
            or any(d.weekday() >= 5 and flag == "1" for d, flag in flags.items())):
        raise ValueError("Incomplete exchange session calendar")
    return flags


def extend(base, today):
    first = base.last_session.date() + timedelta(days=1)
    dates = {}
    while first <= today:
        dates.update(exchange_month(first.replace(day=1)))
        first = max(dates) + timedelta(days=1)
    until = max(dates)
    closed = [pd.Timestamp(d) for d, flag in dates.items() if flag == "0" and d > base.last_session.date()]

    class VerifiedCalendar(type(base)):
        @classmethod
        def bound_max(cls):
            return pd.Timestamp(until)

        @classmethod
        def precomputed_holidays(cls):
            return pd.DatetimeIndex(base.precomputed_holidays()).union(closed)

    return VerifiedCalendar(start=base.first_session, end=pd.Timestamp(until))


def prepare_calendar(today):
    base = xcals.get_calendar("XSHG")
    if today <= base.last_session.date():
        return base
    cal = extend(base, today)
    # A dedicated watchlist process uses the same verified dates for both guards and settlement.
    xcals.register_calendar("XSHG", cal, force=True)
    return cal
