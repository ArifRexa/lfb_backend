from __future__ import annotations

import logging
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


def build_restock_email(
    *,
    client,
    store_name: str,
    week_key: str,
    items: dict,
    restock_suggestion,
):
    """Build the client restock email from one store's extracted sales data."""
    client_email = client.email
    # Temporary test recipient; comment out this next line when going live.
    # client_email = "mdeaqubmia@gmail.com"
    client_email = (
        getattr(settings, "SALES_REPORT_EMAIL_RECIPIENT_OVERRIDE", "mdeaqubmia@gmail.com")
        or client.email
    )

    client_name = client.name or client.email.split("@", 1)[0]
    total_units = sum(
        quantity for quantity in items.values() if isinstance(quantity, (int, float))
    )
    item_rows = []
    for index, (item_name, quantity) in enumerate(list(items.items())[:12]):
        background = "#1c1c1c" if index % 2 == 0 else "#151515"
        item_rows.append(
            f"""
            <tr style="background:{background};">
              <td style="padding:12px 10px;color:#d4d4d4;border-bottom:1px solid #232323;">
                {escape(str(item_name))}
              </td>
              <td style="padding:12px 10px;text-align:right;color:#ffffff;border-bottom:1px solid #232323;font-weight:700;font-variant-numeric:tabular-nums;">
                {escape(str(quantity))}
              </td>
              <td style="padding:12px 10px;text-align:right;color:#666666;border-bottom:1px solid #232323;font-style:italic;font-variant-numeric:tabular-nums;">
                ~&mdash;
              </td>
              <td style="padding:12px 10px;text-align:right;color:#ffffff;border-bottom:1px solid #232323;font-weight:700;font-variant-numeric:tabular-nums;">
                {escape(str(quantity))}
              </td>
            </tr>
            """
        )
    item_rows_html = "".join(item_rows) or (
        '<tr><td colspan="4" style="padding:14px;color:#777777;">'
        "No product detail found.</td></tr>"
    )
    approve_url = build_restock_approval_url(restock_suggestion)
    edit_url = build_restock_edit_url(restock_suggestion)
    reject_url = build_restock_rejection_url(restock_suggestion)

    html_body = f"""
    <!doctype html>
    <html>
      <body style="margin:0;padding:0;background:#d9d9d9;font-family:Arial,Helvetica,sans-serif;color:#d4d4d4;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#d9d9d9;">
          <tr><td align="center" style="padding:24px 12px;">
            <table role="presentation" width="620" cellspacing="0" cellpadding="0" border="0" style="width:100%;max-width:620px;background:#101010;">
              <tr><td style="padding:42px 44px 30px;background:#000000;">
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                  <tr>
                    <td valign="top" style="color:#ffffff;">
                      <div style="font-size:13px;font-weight:800;letter-spacing:4px;">LOADED FOR BEAR</div>
                      <div style="margin-top:7px;font-size:9px;letter-spacing:2px;color:#777777;">MEMPHIS, TENNESSEE</div>
                    </td>
                    <td valign="top" align="right" style="font-size:11px;line-height:1.45;color:#8a8a8a;">
                      Weekly Restock Report<br>{escape(week_key)}
                    </td>
                  </tr>
                </table>
                <div style="height:1px;background:#272727;margin:18px 0 27px;"></div>
                <div style="font-size:29px;line-height:1.2;color:#ffffff;">
                  <strong>Your restock report</strong> <span style="font-weight:300;color:#bdbdbd;">is ready</span>
                </div>
                <div style="margin-top:8px;font-size:13px;color:#777777;">Hattie B's &mdash; {escape(store_name)}</div>
              </td></tr>

              <tr><td style="background:#000000;border-top:1px solid #282828;border-bottom:1px solid #282828;">
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                  <tr>
                    <td width="33.33%" align="center" style="padding:21px 8px;border-right:1px solid #282828;">
                      <div style="font-size:31px;font-weight:800;color:#ffffff;font-variant-numeric:tabular-nums;">{total_units}</div>
                      <div style="margin-top:8px;font-size:9px;letter-spacing:1px;color:#666666;">UNITS SOLD</div>
                    </td>
                    <td width="33.33%" align="center" style="padding:21px 8px;border-right:1px solid #282828;">
                      <div style="font-size:31px;font-weight:800;color:#ffffff;font-variant-numeric:tabular-nums;">{len(items)}</div>
                      <div style="margin-top:8px;font-size:9px;letter-spacing:1px;color:#666666;">ITEMS MOVED</div>
                    </td>
                    <td width="33.33%" align="center" style="padding:21px 8px;">
                      <div style="font-size:31px;font-weight:800;color:#ffffff;font-variant-numeric:tabular-nums;">0</div>
                      <div style="margin-top:8px;font-size:9px;letter-spacing:1px;color:#666666;">RUNNING LOW</div>
                    </td>
                  </tr>
                </table>
              </td></tr>

              <tr><td style="padding:36px 44px 42px;background:#101010;">
                <p style="margin:0 0 28px;font-size:15px;line-height:1.65;color:#a8a8a8;">
                  Hey {escape(str(client_name))} &mdash; your {escape(store_name)} store moved
                  <strong style="color:#ffffff;">{total_units} units</strong> across
                  <strong style="color:#ffffff;">{len(items)} items</strong> last week.
                  Here is your weekly sales breakdown and restock report.
                </p>

                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="font-size:13px;border-collapse:collapse;">
                  <thead><tr style="background:#000000;">
                    <th align="left" style="padding:11px 10px;color:#777777;font-size:9px;letter-spacing:1px;">PRODUCT</th>
                    <th align="right" style="padding:11px 10px;color:#777777;font-size:9px;letter-spacing:1px;">SOLD</th>
                    <th align="right" style="padding:11px 10px;color:#777777;font-size:9px;letter-spacing:1px;">EST. STOCK</th>
                    <th align="right" style="padding:11px 10px;color:#777777;font-size:9px;letter-spacing:1px;">RESTOCK</th>
                  </tr></thead>
                  <tbody>{item_rows_html}</tbody>
                </table>

                <p style="margin:10px 0 30px;font-size:10px;line-height:1.45;color:#555555;font-style:italic;">
                  <span style="color:#ffffff;">&#9679;</span> urgent &nbsp;
                  <span style="color:#737373;">&#9679;</span> low.
                  Dash (&mdash;) means stock is healthy; no reorder this week. Stock levels are estimates.
                </p>

                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                  <tr>
                    <td width="34%" style="padding-right:4px;">
                      <a href="{escape(approve_url, quote=True)}" style="display:block;padding:17px 10px;background:#ffffff;color:#000000;text-align:center;text-decoration:none;font-size:13px;font-weight:800;letter-spacing:.5px;">APPROVE RESTOCK</a>
                    </td>
                    <td width="33%" style="padding:0 4px;">
                      <a href="{escape(edit_url, quote=True)}" style="display:block;padding:16px 10px;border:1px solid #666666;color:#ffffff;text-align:center;text-decoration:none;font-size:13px;font-weight:800;letter-spacing:.5px;">EDIT ORDER</a>
                    </td>
                    <td width="33%" style="padding-left:4px;">
                      <a href="{escape(reject_url, quote=True)}" style="display:block;padding:16px 10px;border:1px solid #8f3434;color:#ff8b8b;text-align:center;text-decoration:none;font-size:13px;font-weight:800;letter-spacing:.5px;">CANCEL</a>
                    </td>
                  </tr>
                </table>
                <p style="margin:12px 0 0;text-align:center;font-size:10px;color:#555555;">
                  Approve ships recommended quantities. Edit lets you adjust before submitting. Delete rejects this week's suggestion. No login required.
                </p>

                <div style="height:1px;background:#242424;margin:30px 0;"></div>
                <p style="margin:0;text-align:center;font-size:10px;line-height:1.7;color:#505050;">
                  This report is generated from your store's weekly sales data.<br>
                  If anything looks off, reply to this email and we will sort it out.
                </p>
                <p style="margin:22px 0 0;text-align:center;font-size:11px;letter-spacing:3px;color:#777777;">
                  LOADED FOR BEAR
                </p>
                <p style="margin:5px 0 0;text-align:center;font-size:10px;color:#555555;">Memphis, TN</p>
              </td></tr>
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
        to=[client_email],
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
            id__in=[context["restock_suggestion"].id for context in email_contexts]
        ).update(email_sent_at=timezone.now())
    except Exception:
        logger.exception("Failed to send sales report restock emails")
