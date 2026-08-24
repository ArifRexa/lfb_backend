from datetime import datetime, timedelta

from django.utils import timezone


def get_week_starts(month_name, year):
    month = datetime.strptime(month_name, "%B").month

    month_start = datetime(year, month, 1)

    if month == 12:
        next_month = datetime(year + 1, 1, 1)
    else:
        next_month = datetime(year, month + 1, 1)

    current_timezone = timezone.get_current_timezone()

    month_start = timezone.make_aware(
        month_start,
        current_timezone,
    )

    next_month_start = timezone.make_aware(
        next_month,
        current_timezone,
    )

    return {
        "week_1_start": month_start,
        "week_2_start": month_start + timedelta(days=7),
        "week_3_start": month_start + timedelta(days=14),
        "week_4_start": month_start + timedelta(days=21),
        "next_month_start": next_month_start,
    }