import base64
from datetime import date, datetime
from pathlib import Path

from django.utils import timezone

LFB_COMPANY_NAME = "LOADED FOR BEAR"
LFB_COMPANY_ADDRESS = "673 S Cooper St, Memphis, TN 38104-5354"
LFB_COMPANY_EMAIL = "billing@wearelfb.com"
LFB_COMPANY_PHONE = "+1 (901) 347-3351"
LFB_COMPANY_WEBSITE = "wearelfb.com"

_LOGO_PATH = (
    Path(__file__).resolve().parent / "static" / "project" / "img" / "light_lfb_logo.png"
)


def lfb_logo_data_uri() -> str:
    encoded = base64.b64encode(_LOGO_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _coerce_to_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def format_lfb_readable_date(value) -> str:
    if value is None or value == "":
        return ""
    coerced = _coerce_to_date(value)
    if coerced is None:
        return str(value)
    return f"{coerced.day}, {coerced.strftime('%B')}, {coerced.strftime('%y')}"


def format_lfb_date_range(start, end) -> str:
    start = _coerce_to_date(start)
    end = _coerce_to_date(end)

    if not start and not end:
        return ""
    if not start:
        return format_lfb_readable_date(end)
    if not end:
        return format_lfb_readable_date(start)
    if start == end:
        return format_lfb_readable_date(start)

    start_month = start.strftime("%b")
    end_month = end.strftime("%b")
    start_year = start.strftime("%y")
    end_year = end.strftime("%y")

    if start.year == end.year and start.month == end.month:
        return f"{start.day}-{end.day} {end_month}, {end_year}"
    if start.year == end.year:
        return f"{start.day} {start_month}-{end.day} {end_month}, {end_year}"
    return (
        f"{start.day} {start_month}, {start_year}-"
        f"{end.day} {end_month}, {end_year}"
    )


def format_lfb_readable_datetime(value=None) -> str:
    value = value or timezone.now()
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    hour = value.strftime("%I").lstrip("0") or "12"
    return (
        f"{value.day}, {value.strftime('%B')}, {value.strftime('%y')}, "
        f"{hour}:{value.strftime('%M %p')}"
    )
