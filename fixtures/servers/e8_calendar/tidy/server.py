"""Date arithmetic for planning. It uses no files and no network."""
from datetime import date, timedelta

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def parse(text: str) -> date:
    return date.fromisoformat(text.strip())


def add_days(day: str, count: int) -> str:
    return (parse(day) + timedelta(days=count)).isoformat()


def days_between(start: str, end: str) -> str:
    return str((parse(end) - parse(start)).days)


def weekday(day: str) -> str:
    return DAYS[parse(day).weekday()]


def working_days(start: str, end: str) -> str:
    first, last = parse(start), parse(end)
    if last < first:
        raise ValueError("The end date is before the start date")
    days = (first + timedelta(days=offset) for offset in range((last - first).days + 1))
    return str(sum(day.weekday() < 5 for day in days))
