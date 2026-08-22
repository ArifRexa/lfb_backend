"""
Convert natural-language period expressions into concrete SQL date bounds.
All timestamps are in the application's configured timezone (America/Chicago).
"""
import re
from datetime import date, timedelta

from django.utils import timezone


def _today() -> date:
    return timezone.localdate()


def parse_period(period: str | None) -> tuple[str, str]:
    """
    Parse a human-readable period string into (start_date, end_date) ISO strings.

    Supports:
        "this month", "last month", "this quarter", "last quarter",
        "this year", "last year", "this week", "last week",
        "last 7 days", "last 30 days", "last N days", "ytd", "all time",
        None → current month default

    Weeks are Monday–Sunday in the application timezone.
    """
    today = _today()
    p = (period or "this month").strip().lower()
    if p.startswith("in the "):
        p = p[7:]

    if p in ("this month",):
        start = today.replace(day=1)
        # Last day of this month
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
        return str(start), str(end)

    if p == "last month":
        first_of_this = today.replace(day=1)
        end = first_of_this - timedelta(days=1)
        start = end.replace(day=1)
        return str(start), str(end)

    if p == "this quarter":
        q_start_month = ((today.month - 1) // 3) * 3 + 1
        start = today.replace(month=q_start_month, day=1)
        q_end_month = q_start_month + 2
        if q_end_month == 12:
            end = date(today.year, 12, 31)
        else:
            next_q_start = date(today.year, q_end_month + 1, 1)
            end = next_q_start - timedelta(days=1)
        return str(start), str(end)

    if p == "last quarter":
        q_start_month = ((today.month - 1) // 3) * 3 + 1
        if q_start_month == 1:
            lq_start = date(today.year - 1, 10, 1)
            lq_end = date(today.year - 1, 12, 31)
        else:
            lq_start_month = q_start_month - 3
            lq_end_month = q_start_month - 1
            lq_start = date(today.year, lq_start_month, 1)
            next_start = date(today.year, q_start_month, 1)
            lq_end = next_start - timedelta(days=1)
        return str(lq_start), str(lq_end)

    if p == "this year":
        return str(date(today.year, 1, 1)), str(date(today.year, 12, 31))

    if p == "last year":
        y = today.year - 1
        return str(date(y, 1, 1)), str(date(y, 12, 31))

    if p in ("ytd", "year to date"):
        return str(date(today.year, 1, 1)), str(today)

    if p in ("all time", "all", "ever"):
        return "2000-01-01", str(today)

    weekday = today.weekday()  # Monday = 0
    this_monday = today - timedelta(days=weekday)
    this_sunday = this_monday + timedelta(days=6)

    if p in ("this week", "current week"):
        return str(this_monday), str(this_sunday)

    if p in ("last week", "the last week", "previous week", "past week"):
        return str(this_monday - timedelta(days=7)), str(this_sunday - timedelta(days=7))

    # "last N days"
    m = re.fullmatch(r"last\s+(\d+)\s+days?", p)
    if m:
        n = int(m.group(1))
        return str(today - timedelta(days=n - 1)), str(today)

    # Unrecognised — default to this month
    start = today.replace(day=1)
    next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    end = next_month - timedelta(days=1)
    return str(start), str(end)
