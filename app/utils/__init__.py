import calendar
from datetime import datetime, timedelta, date
import io
import os
from PIL import Image
from django.core.files.base import ContentFile
from django.utils.dateparse import parse_duration
from decimal import ROUND_HALF_UP, Decimal


def str_to_bool(value) -> bool:
    if isinstance(value, bool):  # Already a boolean
        return value
    if not isinstance(value, str):  # Handles None and non-string values
        return False
    return value.strip().lower() in {"true", "1", "yes"}


def get_last_date_of_week(year: int, week: int) -> datetime:
    """
    Returns the last date (Sunday) of a given ISO week and year.

    """
    # ISO weeks start on Monday, and week 1 is the week with the first Thursday of the year
    first_week_start = datetime.fromisocalendar(
        year, week, 1
    )  # Get Monday of the given week
    last_date = first_week_start + timedelta(days=6)  # Sunday of that week
    return last_date


def get_first_date_of_current_month() -> date:
    """
    Returns the first date of a given month and year.

    """
    today = datetime.today()
    return datetime(today.year, month=today.month, day=1).date()


def get_last_date_of_current_month() -> date:
    """
    Returns the last date of a current month and year.

    """
    today = datetime.today()
    return datetime(
        today.year,
        month=today.month,
        day=calendar.monthrange(today.year, today.month)[1],
    ).date()


def convert_to_webp(value, quality=80) -> ContentFile | None:
    if not value:
        return

    # Open uploaded image
    img = Image.open(value)

    # Convert to RGB
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")

    buffer = io.BytesIO()
    img.save(buffer, format="WEBP", quality=quality)
    new_name = os.path.splitext(value.name)[0] + ".webp"
    return ContentFile(buffer.getvalue(), name=new_name)


def _strip_trailing_zeros(v: Decimal) -> Decimal:
    """Strip trailing zeros without scientific notation (e.g. 100.000 → 100)."""
    formatted = format(v, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return Decimal(formatted)


def as_money(v: Decimal) -> Decimal:
    """Cap money at 3dp only when needed; preserve provided precision otherwise."""
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    exp = v.as_tuple().exponent
    if isinstance(exp, int) and exp < -3:
        v = v.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return _strip_trailing_zeros(v)


def format_money(value) -> str:
    """Format money with thousand separators; up to 3dp, no forced trailing zeros."""
    if value is None or value == "":
        return ""
    d = as_money(value if isinstance(value, Decimal) else Decimal(str(value)))
    formatted = format(d, "f")
    if "." in formatted:
        whole, frac = formatted.split(".", 1)
    else:
        whole, frac = formatted, ""
    sign = ""
    if whole.startswith("-"):
        sign = "-"
        whole = whole[1:]
    whole_with_commas = f"{int(whole):,}" if whole else "0"
    if frac:
        return f"{sign}{whole_with_commas}.{frac}"
    return f"{sign}{whole_with_commas}"


def format_duration_hhmmss(value):
    if value in (None, ""):
        return value

    duration = value if isinstance(value, timedelta) else parse_duration(str(value))
    if duration is None:
        return value

    total_seconds = int(duration.total_seconds())
    sign = "-" if total_seconds < 0 else ""
    total_seconds = abs(total_seconds)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{sign}{hours:02}:{minutes:02}:{seconds:02}"


def format_duration_hhmmday(value):
    if value in (None, ""):
        return value

    duration = value if isinstance(value, timedelta) else parse_duration(str(value))
    if duration is None:
        return value

    total_seconds = int(duration.total_seconds())
    sign = "-" if total_seconds < 0 else ""
    total_seconds = abs(total_seconds)
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{sign}{days} {hours:02}:{minutes:02}:{seconds:02}"
