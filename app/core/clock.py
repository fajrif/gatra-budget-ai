"""The users' time zone. Dates the user sees or that reset (the daily token quota) are WIB."""

from datetime import date, datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7), "WIB")  # Asia/Jakarta, which has no daylight saving


def today_wib() -> date:
    return datetime.now(WIB).date()
