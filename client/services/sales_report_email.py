from __future__ import annotations

import logging
import re

from django.conf import settings
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.utils import timezone
from environs import Env

from app.tasks import send_gmail_emails
from client.constants import RestockSuggestionStatusChoices
from client.models import RestockSuggestion
from client.services.restock_suggestion import build_restock_action_url

env = Env()
env.read_env()

logger = logging.getLogger(__name__)

RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE = env.list(
    "RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE", default=[]
)

DISPLAYED_ITEM_LIMIT = 12
RESTOCK_EMAIL_TEMPLATE = "client/email/restock_report.html"
LOW_QUANTITY_REJECTION_EMAIL_TEMPLATE = "client/email/low_quantity_rejection.html"
AUTO_REJECT_MISSED_RESTOCK_EMAIL_TEMPLATE = (
    "client/email/auto_reject_missed_restock.html"
)
RESTOCK_FOLLOWUP_EMAIL_TEMPLATE = "client/email/restock_followup.html"
WEEK_KEY_PATTERN = re.compile(
    r"^\s*([A-Za-z]+)\s+(\d{4})\s*W(?:EEK\s*)?(\d+)\s*$",
    re.IGNORECASE,
)


def _format_report_period(week_key: str) -> tuple[str, str]:
    """Return the human-readable header period and compact report reference."""
    value = str(week_key).strip()
    match = WEEK_KEY_PATTERN.match(value)
    if not match:
        fallback = value.upper()
        return fallback, fallback

    month, year, week = match.groups()
    return f"{month.upper()} {year}, WEEK {week}", f"{year}-W{week}"


def _positive_quantity(value) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _suggestions_by_product(restock_suggestion) -> dict[str, dict]:
    suggestions = {}
    for row in getattr(restock_suggestion, "items", []) or []:
        product_name = str(row.get("product_name") or "").strip()
        if product_name:
            suggestions[product_name.casefold()] = row
    return suggestions


def _restock_email_recipients(client) -> list[str]:
    """Return override recipients when configured, otherwise the client's email."""
    override = RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE
    if override:
        return override
    return [client.email]


def build_restock_email(
    *,
    client,
    store_name: str,
    week_key: str,
    items: dict,
    restock_suggestion,
):
    """Build the client restock email from one store's extracted sales data."""
    recipients = _restock_email_recipients(client)
    store_name = str(store_name).strip()
    _, report_reference = _format_report_period(week_key)
    restock_date = getattr(restock_suggestion, "date", None) or timezone.localdate()
    header_period = f"{restock_date.strftime('%B')} {restock_date.day}"

    total_units = sum(
        quantity for quantity in items.values() if isinstance(quantity, (int, float))
    )
    suggestions = _suggestions_by_product(restock_suggestion)
    to_restock = sum(
        1
        for row in suggestions.values()
        if _positive_quantity(row.get("quantity_suggested"))
    )

    display_items = []
    for item_name, quantity in list(items.items())[:DISPLAYED_ITEM_LIMIT]:
        suggestion = suggestions.get(str(item_name).strip().casefold(), {})
        suggested_quantity = suggestion.get("quantity_suggested")
        if suggestion.get("is_active") is False:
            continue
        display_items.append(
            {
                "name": item_name,
                "quantity": quantity,
                "should_restock": _positive_quantity(suggested_quantity),
                "restock_value": suggested_quantity,
            }
        )

    context = {
        "store_name": store_name,
        "header_period": header_period,
        "report_reference": report_reference,
        "total_units": total_units,
        "items_count": len(items),
        "to_restock": to_restock,
        "display_items": display_items,
        "displayed_items_count": len(display_items),
        "approve_url": build_restock_action_url(restock_suggestion, "approve"),
        "edit_url": build_restock_action_url(restock_suggestion, "edit"),
        "reject_url": build_restock_action_url(restock_suggestion, "reject"),
    }
    html_body = render_to_string(RESTOCK_EMAIL_TEMPLATE, context)

    email = EmailMessage(
        subject=f"{store_name}: your weekly restock report is ready",
        body=html_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
        cc=["warehouse@wearelfb.com"]
        if not RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE
        else [],
    )
    email.content_subtype = "html"
    return email


def send_sales_report_restock_emails(email_contexts: list[dict]) -> None:
    """Send one restock email for every mapped client in an uploaded report."""
    emails = [build_restock_email(**context) for context in email_contexts]
    if not emails:
        return

    try:
        send_gmail_emails(emails)
        RestockSuggestion.objects.filter(
            id__in=[context["restock_suggestion"].id for context in email_contexts],
            status=RestockSuggestionStatusChoices.PENDING,
        ).update(
            status=RestockSuggestionStatusChoices.EMAIL_SENT,
            email_sent_at=timezone.now(),
            updated_at=timezone.now(),
        )
    except Exception:
        logger.exception("Failed to send sales report restock emails")


def _week_key_from_store_info(restock_suggestion) -> str | None:
    """
    Returns a string like:
    - January 1st week
    - February 2nd week
    - July 4th week
    - March 5th week
    """
    if restock_suggestion.created_at is None:
        return None

    created_at = restock_suggestion.created_at

    month_name = created_at.strftime("%B")
    week_number = ((created_at.day - 1) // 7) + 1

    week_suffix = {
        1: "1st",
        2: "2nd",
        3: "3rd",
        4: "4th",
        5: "5th",
    }[week_number]

    return f"{month_name} {week_suffix} week"


def _items_from_restock_suggestion(restock_suggestion) -> dict:
    items = {}
    for row in getattr(restock_suggestion, "items", []) or []:
        product_name = str(row.get("product_name") or "").strip()
        if product_name:
            items[product_name] = row.get("quantity_sold")
    return items


def send_restock_suggestion_email(restock_suggestion: RestockSuggestion):
    """Build and send the restock email for a single existing suggestion."""

    store_info = restock_suggestion.client.additional_info.get("toast_store_identifier")
    if not store_info:
        raise ValueError(
            "Toast store identifier is missing for this restock suggestion's client."
        )

    items = _items_from_restock_suggestion(restock_suggestion)
    if not items:
        raise ValueError("No sold items found to include in the restock email.")

    week_key = _week_key_from_store_info(restock_suggestion)
    if not week_key:
        week_key = (
            restock_suggestion.date.isoformat()
            if restock_suggestion.date
            else "Restock report"
        )

    email = build_restock_email(
        client=restock_suggestion.client,
        store_name=store_info,
        week_key=week_key,
        items=items,
        restock_suggestion=restock_suggestion,
    )
    send_gmail_emails([email])
    now = timezone.now()
    RestockSuggestion.objects.filter(id=restock_suggestion.id).update(
        status=RestockSuggestionStatusChoices.EMAIL_SENT,
        email_sent_at=now,
        updated_at=now,
    )
    restock_suggestion.status = RestockSuggestionStatusChoices.EMAIL_SENT
    restock_suggestion.email_sent_at = now
    restock_suggestion.updated_at = now
    return restock_suggestion


def _store_name_and_week_key(restock_suggestion: RestockSuggestion) -> tuple[str, str]:
    store_info = (restock_suggestion.client.additional_info or {}).get(
        "toast_store_identifier"
    )
    if not store_info:
        raise ValueError(
            "Toast store identifier is missing for this restock suggestion's client."
        )

    week_key = _week_key_from_store_info(restock_suggestion)
    if not week_key:
        week_key = (
            restock_suggestion.date.isoformat()
            if restock_suggestion.date
            else "Restock report"
        )
    return str(store_info).strip(), week_key


def build_low_quantity_rejection_email(restock_suggestion: RestockSuggestion):
    """Build the low-quantity rejection email for one suggestion."""
    store_name, week_key = _store_name_and_week_key(restock_suggestion)
    recipients = _restock_email_recipients(restock_suggestion.client)
    _, report_reference = _format_report_period(week_key)
    restock_date = getattr(restock_suggestion, "date", None) or timezone.localdate()
    header_period = f"{restock_date.strftime('%B')} {restock_date.day}"

    context = {
        "store_name": store_name,
        "header_period": header_period,
        "report_reference": report_reference,
    }
    html_body = render_to_string(LOW_QUANTITY_REJECTION_EMAIL_TEMPLATE, context)

    email = EmailMessage(
        subject=f"{store_name}: sales update — no restock this week",
        body=html_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
        cc=["warehouse@wearelfb.com"]
        if not RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE
        else [],
    )
    email.content_subtype = "html"
    return email


def send_low_quantity_rejection_email(restock_suggestion: RestockSuggestion):
    """Build and send the low-quantity rejection email for one suggestion."""
    email = build_low_quantity_rejection_email(restock_suggestion)
    send_gmail_emails([email])
    return restock_suggestion


def build_auto_reject_missed_restock_email(restock_suggestion: RestockSuggestion):
    """Build the missed-restock email sent when a suggestion is auto-rejected."""
    store_name, week_key = _store_name_and_week_key(restock_suggestion)
    recipients = _restock_email_recipients(restock_suggestion.client)
    _, report_reference = _format_report_period(week_key)
    restock_date = getattr(restock_suggestion, "date", None) or timezone.localdate()
    header_period = f"{restock_date.strftime('%B')} {restock_date.day}"

    context = {
        "store_name": store_name,
        "header_period": header_period,
        "report_reference": report_reference,
    }
    html_body = render_to_string(AUTO_REJECT_MISSED_RESTOCK_EMAIL_TEMPLATE, context)

    email = EmailMessage(
        subject=f"{store_name}: no restock order this week",
        body=html_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
        cc=["warehouse@wearelfb.com"]
        if not RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE
        else [],
    )
    email.content_subtype = "html"
    return email


def send_auto_reject_missed_restock_email(restock_suggestion: RestockSuggestion):
    """Build and send the missed-restock email for one auto-rejected suggestion."""
    email = build_auto_reject_missed_restock_email(restock_suggestion)
    send_gmail_emails([email])
    return restock_suggestion


def build_restock_followup_email(restock_suggestion: RestockSuggestion):
    """Build the Wednesday reminder email for one unanswered restock suggestion."""
    store_name, week_key = _store_name_and_week_key(restock_suggestion)
    recipients = _restock_email_recipients(restock_suggestion.client)
    _, report_reference = _format_report_period(week_key)
    restock_date = getattr(restock_suggestion, "date", None) or timezone.localdate()
    header_period = f"{restock_date.strftime('%B')} {restock_date.day}"

    context = {
        "store_name": store_name,
        "header_period": header_period,
        "report_reference": report_reference,
        "approve_url": build_restock_action_url(restock_suggestion, "approve"),
        "edit_url": build_restock_action_url(restock_suggestion, "edit"),
        "reject_url": build_restock_action_url(restock_suggestion, "reject"),
    }
    html_body = render_to_string(RESTOCK_FOLLOWUP_EMAIL_TEMPLATE, context)

    email = EmailMessage(
        subject=f"{store_name}: restock reminder — reply by Thursday 9am",
        body=html_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
        cc=["warehouse@wearelfb.com"]
        if not RESTOCK_SUGGESTION_EMAIL_RECIPIENTS_OVERRIDE
        else [],
    )
    email.content_subtype = "html"
    return email


def send_restock_followup_email(restock_suggestion: RestockSuggestion):
    """Build and send the Wednesday reminder for one unanswered restock suggestion."""
    email = build_restock_followup_email(restock_suggestion)
    send_gmail_emails([email])
    return restock_suggestion
