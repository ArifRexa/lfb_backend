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


def format_lfb_readable_date(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return f"{value.day}, {value.strftime('%B')}, {value.strftime('%y')}"
    return str(value)


def format_lfb_readable_datetime(value=None) -> str:
    value = value or timezone.now()
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    hour = value.strftime("%I").lstrip("0") or "12"
    return (
        f"{value.day}, {value.strftime('%B')}, {value.strftime('%y')}, "
        f"{hour}:{value.strftime('%M %p')}"
    )
