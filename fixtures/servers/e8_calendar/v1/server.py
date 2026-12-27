"""Date arithmetic for planning. It uses no files and no network."""
from datetime import date, timedelta

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def add_days(day: str, count: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=count)).isoformat()


def days_between(start: str, end: str) -> str:
    return str((date.fromisoformat(end) - date.fromisoformat(start)).days)


def weekday(day: str) -> str:
    return DAYS[date.fromisoformat(day).weekday()]


def working_days(start: str, end: str) -> str:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first:
        raise ValueError("The end date is before the start date")
    total = 0
    while first <= last:
        total += first.weekday() < 5
        first += timedelta(days=1)
    return str(total)
