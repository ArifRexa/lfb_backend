from __future__ import annotations

import logging
import re
from html import escape

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone

from app.tasks import send_gmail_emails
from client.models import RestockSuggestion
from client.services.restock_suggestion import (
    build_restock_approval_url,
    build_restock_edit_url,
    build_restock_rejection_url,
)

logger = logging.getLogger(__name__)

DISPLAYED_ITEM_LIMIT = 12
# Email clients rarely load custom @font-face; name the brand faces first so
# installed copies render, then fall back to close system fonts.
HEADLINE_FONT = (
    "'Futura Now Headline ExtraBold','Futura Now Headline',"
    "Futura,'Futura PT','Century Gothic','Trebuchet MS',Helvetica,Arial,sans-serif"
)
LABEL_FONT = (
    "Futura,'Futura PT','Century Gothic','Avenir Next',Avenir,"
    "'Trebuchet MS',Helvetica,Arial,sans-serif"
)
BODY_FONT = "Courier,'Courier New',Consolas,Monaco,monospace"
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
    override = getattr(settings, "SALES_REPORT_EMAIL_RECIPIENT_OVERRIDE", None) or []
    if isinstance(override, str):
        override = [override]
    recipients = [email.strip() for email in override if email and str(email).strip()]
    if recipients:
        return recipients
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
    escaped_store_name = escape(store_name)
    header_period, report_reference = _format_report_period(week_key)

    total_units = sum(
        quantity for quantity in items.values() if isinstance(quantity, (int, float))
    )
    suggestions = _suggestions_by_product(restock_suggestion)
    to_restock = sum(
        1
        for row in suggestions.values()
        if _positive_quantity(row.get("quantity_suggested"))
    )

    item_rows = []
    displayed_items = list(items.items())[:DISPLAYED_ITEM_LIMIT]
    for index, (item_name, quantity) in enumerate(displayed_items):
        suggestion = suggestions.get(str(item_name).strip().casefold(), {})
        suggested_quantity = suggestion.get("quantity_suggested")
        should_restock = _positive_quantity(suggested_quantity)
        background = "#171716" if index % 2 == 0 else "#1C1C1A"
        first_row_padding = "24px" if index == 0 else "15px"
        border = "none" if index == len(displayed_items) - 1 else "1px solid #252422"
        product_color = "#EFEDE8" if should_restock else "#A8A399"
        restock_value = escape(str(suggested_quantity)) if should_restock else "&mdash;"
        restock_color = "#FF3D10" if should_restock else "#6A655C"

        item_rows.append(
            f"""
            <tr>
              <td class="rowpadl" style="padding:{first_row_padding} 10px 15px 44px;background:{background};border-bottom:{border};font-family:{BODY_FONT};font-size:14px;line-height:1.4;color:{product_color};">
                {escape(str(item_name))}
              </td>
              <td width="54" align="right" style="padding:{first_row_padding} 10px 15px;background:{background};border-bottom:{border};font-family:{BODY_FONT};font-size:14px;color:#A8A399;">
                {escape(str(quantity))}
              </td>
              <td width="72" align="right" class="rowpadr" style="padding:{first_row_padding} 44px 15px 10px;background:{background};border-bottom:{border};white-space:nowrap;">
                <span style="font-family:{HEADLINE_FONT};font-size:14px;color:{restock_color};">{restock_value}</span>
              </td>
            </tr>
            """
        )

    item_rows_html = "".join(item_rows) or (
        f'<tr><td colspan="3" style="padding:24px 48px;font-family:{BODY_FONT};'
        'font-size:14px;color:#6A655C;">No product detail found.</td></tr>'
    )
    approve_url = build_restock_approval_url(restock_suggestion)
    edit_url = build_restock_edit_url(restock_suggestion)
    reject_url = build_restock_rejection_url(restock_suggestion)

    html_body = f"""
    <!DOCTYPE html>
    <html lang="en">
      <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <meta name="color-scheme" content="dark only">
        <meta name="supported-color-schemes" content="dark only">
        <title>{escaped_store_name} &mdash; weekly sales report</title>
        <style>
          body {{ margin:0; padding:0; width:100% !important; background:#070707; }}
          a {{ text-decoration:none; }}
          .btn:hover {{ opacity:.85; }}
          @media (max-width:620px) {{
            .wrap {{ width:100% !important; }}
            .pad {{ padding-left:26px !important; padding-right:26px !important; }}
            .hero {{ font-size:31px !important; }}
            .rowpadl {{ padding-left:26px !important; }}
            .rowpadr {{ padding-right:26px !important; }}
            .action-cell {{ display:block !important; width:100% !important; padding:0 0 12px !important; }}
            .action-gap {{ display:none !important; width:0 !important; height:0 !important; }}
          }}
        </style>
      </head>
      <body style="margin:0;padding:0;background:#070707;">
        <div style="display:none;max-height:0;overflow:hidden;opacity:0;">
          {total_units} units across {len(items)} items. {to_restock} lines are worth restocking.
        </div>

        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#070707;">
          <tr><td align="center" style="padding:40px 12px;">
            <table role="presentation" class="wrap" width="600" cellpadding="0" cellspacing="0" border="0" style="width:600px;max-width:600px;background:#171716;">
              <tr><td height="4" bgcolor="#FF3D10" style="background:#FF3D10;font-size:0;line-height:0;">&nbsp;</td></tr>

              <tr>
                <td class="pad" bgcolor="#0D0D0C" style="background:#0D0D0C;padding:30px 48px;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td valign="middle">
                      <div style="font-family:{LABEL_FONT};font-size:14px;font-weight:600;letter-spacing:4px;color:#EFEDE8;">LOADED FOR BEAR</div>
                      <div style="font-family:{LABEL_FONT};font-size:8px;letter-spacing:2px;color:#6A655C;padding-top:7px;">MEMPHIS, TENNESSEE</div>
                    </td>
                    <td align="right" valign="middle" style="font-family:{LABEL_FONT};font-size:9px;line-height:1.8;letter-spacing:1.8px;color:#6A655C;">
                      WEEKLY SALES REPORT<br>{escape(header_period)}
                    </td>
                  </tr></table>
                </td>
              </tr>

              <tr>
                <td class="pad" style="padding:52px 48px 44px;">
                  <div style="font-family:{LABEL_FONT};font-size:9px;letter-spacing:2.4px;color:#6A655C;padding-bottom:20px;">PREPARED FOR</div>
                  <div class="hero" style="font-family:{HEADLINE_FONT};font-size:38px;font-weight:normal;line-height:1.15;letter-spacing:-0.6px;color:#EFEDE8;">
                    Hattie B&rsquo;s, {escaped_store_name}
                  </div>
                  <div style="font-family:{BODY_FONT};font-size:16px;line-height:1.65;color:#A8A399;padding-top:20px;max-width:400px;">
                    A steady week at {escaped_store_name}. Here is what sold, and our recommendation for restock.
                  </div>
                </td>
              </tr>

              <tr>
                <td bgcolor="#1E1E1C" style="background:#1E1E1C;border-top:1px solid #2E2D2A;border-bottom:1px solid #2E2D2A;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td width="50%" align="center" valign="top" style="padding:30px 6px;">
                      <div style="font-family:{HEADLINE_FONT};font-size:36px;font-weight:normal;line-height:1;letter-spacing:-0.5px;color:#EFEDE8;">{total_units}</div>
                      <div style="font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.8px;color:#6A655C;padding-top:11px;">UNITS SOLD</div>
                    </td>
                    <td width="50%" align="center" valign="top" style="border-left:1px solid #2E2D2A;padding:30px 6px;">
                      <div style="font-family:{HEADLINE_FONT};font-size:36px;font-weight:normal;line-height:1;letter-spacing:-0.5px;color:#FF3D10;">{to_restock}</div>
                      <div style="font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.8px;color:#6A655C;padding-top:11px;">TO RESTOCK</div>
                    </td>
                  </tr></table>
                </td>
              </tr>

              <tr>
                <td class="pad" style="padding:30px 48px 44px;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td style="font-family:{LABEL_FONT};font-size:9px;letter-spacing:2.4px;color:#EFEDE8;">THE WEEK, LINE BY LINE</td>
                    <td align="right" style="font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.8px;color:#6A655C;">{len(displayed_items)} ITEMS</td>
                  </tr></table>
                </td>
              </tr>
              <tr>
                <td>
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                    <tr>
                      <td class="rowpadl" style="padding:0 10px 18px 44px;font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.6px;color:#6A655C;border-bottom:1px solid #2E2D2A;">PRODUCT</td>
                      <td width="54" align="right" style="padding:0 10px 18px;font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.6px;color:#6A655C;border-bottom:1px solid #2E2D2A;">SOLD</td>
                      <td width="72" align="right" class="rowpadr" style="padding:0 44px 18px 10px;font-family:{LABEL_FONT};font-size:9px;letter-spacing:1.6px;color:#6A655C;border-bottom:1px solid #2E2D2A;">RESTOCK</td>
                    </tr>
                    {item_rows_html}
                  </table>
                </td>
              </tr>

              <tr>
                <td class="pad" style="padding:44px 48px 0;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td style="border-top:1px solid #2E2D2A;font-size:0;line-height:0;height:1px;">&nbsp;</td>
                    <td width="40" align="center" style="font-family:{LABEL_FONT};font-size:11px;line-height:1;color:#FF3D10;">&#9670;</td>
                    <td style="border-top:1px solid #2E2D2A;font-size:0;line-height:0;height:1px;">&nbsp;</td>
                  </tr></table>
                </td>
              </tr>

              <tr>
                <td class="pad" style="padding:36px 48px 0;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td class="action-cell" width="50%" bgcolor="#EFEDE8" style="background:#EFEDE8;">
                      <a class="btn" href="{escape(approve_url, quote=True)}" style="display:block;padding:16px 8px;font-family:{HEADLINE_FONT};font-size:10px;letter-spacing:1.5px;color:#171716;text-align:center;">APPROVE RESTOCK</a>
                    </td>
                    <td class="action-gap" width="10" style="font-size:0;line-height:0;">&nbsp;</td>
                    <td class="action-cell" width="50%" style="border:1px solid #3C3A36;">
                      <a class="btn" href="{escape(edit_url, quote=True)}" style="display:block;padding:15px 8px;font-family:{HEADLINE_FONT};font-size:10px;letter-spacing:1.5px;color:#EFEDE8;text-align:center;">EDIT ORDER</a>
                    </td>
                  </tr></table>
                  <div style="font-family:{BODY_FONT};font-size:13px;line-height:1.65;color:#6A655C;padding-top:18px;text-align:center;">
                    <a href="{escape(reject_url, quote=True)}" style="color:#A8A399;text-decoration:underline;">No, thanks. I&rsquo;ll pass this week</a>
                  </div>
                  <div style="font-family:{BODY_FONT};font-size:13px;line-height:1.65;color:#6A655C;padding-top:20px;">
                    Approving ships the recommended quantities. Edit lets you adjust them before submitting. No login required.
                  </div>
                </td>
              </tr>

              <tr><td height="52" style="font-size:0;line-height:0;">&nbsp;</td></tr>

              <tr>
                <td class="pad" bgcolor="#0D0D0C" style="background:#0D0D0C;padding:32px 48px;">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                    <td valign="middle" width="34" style="padding-right:16px;font-family:{LABEL_FONT};font-size:20px;color:#6A655C;">&#9670;</td>
                    <td valign="middle" style="font-family:{LABEL_FONT};font-size:9px;line-height:1.9;letter-spacing:1.4px;color:#6A655C;">
                      LOADED FOR BEAR &nbsp;&middot;&nbsp; MEMPHIS, TENNESSEE<br>REPORT {escape(report_reference)}
                    </td>
                  </tr></table>
                </td>
              </tr>
            </table>
          </td></tr>
        </table>
      </body>
    </html>
    """

    email = EmailMessage(
        subject=f"{store_name}: your weekly restock report is ready",
        body=html_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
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
            status=RestockSuggestion.RestockSuggestionStatusChoices.PENDING,
        ).update(
            status=RestockSuggestion.RestockSuggestionStatusChoices.EMAIL_SENT,
            email_sent_at=timezone.now(),
            updated_at=timezone.now(),
        )
    except Exception:
        logger.exception("Failed to send sales report restock emails")


def _week_key_from_store_info(last_week_sells_info) -> str | None:
    """Best-effort week label for the email header (items come from the suggestion)."""
    if not isinstance(last_week_sells_info, dict) or not last_week_sells_info:
        return None

    # Legacy flat shape from older notebook exports.
    if last_week_sells_info.get("week") and isinstance(
        last_week_sells_info.get("items"), dict
    ):
        return str(last_week_sells_info["week"])

    return str(next(reversed(list(last_week_sells_info.keys()))))


def _items_from_restock_suggestion(restock_suggestion) -> dict:
    items = {}
    for row in getattr(restock_suggestion, "items", []) or []:
        product_name = str(row.get("product_name") or "").strip()
        if product_name:
            items[product_name] = row.get("quantity_sold")
    return items


def send_restock_suggestion_email(restock_suggestion: RestockSuggestion):
    """Build and send the restock email for a single existing suggestion."""
    from client.models import AdditionalStoreInfo

    try:
        store_info = AdditionalStoreInfo.objects.get(client=restock_suggestion.client)
    except AdditionalStoreInfo.DoesNotExist as exc:
        raise ValueError(
            "Additional store info is missing for this restock suggestion's client."
        ) from exc

    items = _items_from_restock_suggestion(restock_suggestion)
    if not items:
        raise ValueError("No sold items found to include in the restock email.")

    week_key = _week_key_from_store_info(store_info.last_week_sells_info)
    if not week_key:
        week_key = (
            restock_suggestion.date.isoformat()
            if restock_suggestion.date
            else "Restock report"
        )

    email = build_restock_email(
        client=restock_suggestion.client,
        store_name=store_info.store_name,
        week_key=week_key,
        items=items,
        restock_suggestion=restock_suggestion,
    )
    send_gmail_emails([email])
    now = timezone.now()
    RestockSuggestion.objects.filter(id=restock_suggestion.id).update(
        status=RestockSuggestion.RestockSuggestionStatusChoices.EMAIL_SENT,
        email_sent_at=now,
        updated_at=now,
    )
    restock_suggestion.status = (
        RestockSuggestion.RestockSuggestionStatusChoices.EMAIL_SENT
    )
    restock_suggestion.email_sent_at = now
    restock_suggestion.updated_at = now
    return restock_suggestion
