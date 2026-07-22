from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.mail import EmailMessage
from django.utils import timezone

from ai_agents.models import Badge, BadgeResolutionMethod
from purchase_order.constants import OrderStatusChoices
from purchase_order.models import Order, VendorFollowup, VendorFollowUpAction


def execute_vendor_followup_action(action: VendorFollowUpAction):
    """
    Execute a vendor follow-up action (send email or slack message).
    """
    from app.utils.backends.email import GmailBackend
    from integration.models import SlackAccount
    from integration.services.slack import SlackService

    order = action.order
    vendor = order.vendor

    if action.action_type == VendorFollowUpAction.ActionTypeChoices.SEND_EMAIL:
        params = action.parameters
        email = EmailMessage(
            subject=params.get("subject", f"Following up on {order.po_number}"),
            body=params.get("body", ""),
            to=[params.get("to", vendor.primary_contact_email or vendor.email or "")],
        )

        if params.get("in_reply_to"):
            email.extra_headers["In-Reply-To"] = params.get("in_reply_to")
            email.extra_headers["References"] = params.get("in_reply_to")

        try:
            GmailBackend.send_batch_emails([email])
            action.state = VendorFollowUpAction.StateChoices.SENT
            action.sent_at = timezone.now()
            action.save(update_fields=["state", "sent_at"])
            return {"success": True, "message": "Email sent"}
        except Exception as e:
            action.state = VendorFollowUpAction.StateChoices.FAILED
            action.error_message = str(e)
            action.save(update_fields=["state", "error_message"])
            return {"success": False, "error": str(e)}

    elif action.action_type == VendorFollowUpAction.ActionTypeChoices.SEND_SLACK:
        params = action.parameters
        channel_name = params.get("channel", "#vendor-followups")
        message = params.get("message", "")

        slack_account = SlackAccount.objects.filter(is_active=True).first()
        if not slack_account:
            action.error_message = "No active Slack account found"
            action.state = VendorFollowUpAction.StateChoices.FAILED
            action.save(update_fields=["state", "error_message"])
            return {"success": False, "error": "No active Slack account"}

        try:
            slack_service = SlackService(slack_account)
            channel_id = channel_name.lstrip("#")
            response = slack_service.send_message(
                channel_id=channel_id,
                text=message,
            )

            if response.get("ok"):
                action.state = VendorFollowUpAction.StateChoices.SENT
                action.sent_at = timezone.now()
                action.save(update_fields=["state", "sent_at"])
                return {"success": True, "message": "Slack message sent"}
            else:
                error = response.get("error", "Unknown error")
                action.error_message = error
                action.state = VendorFollowUpAction.StateChoices.FAILED
                action.save(update_fields=["state", "error_message"])
                return {"success": False, "error": error}
        except Exception as e:
            action.error_message = str(e)
            action.state = VendorFollowUpAction.StateChoices.FAILED
            action.save(update_fields=["state", "error_message"])
            return {"success": False, "error": str(e)}

    return {"success": False, "error": "Unknown action type"}


@shared_task(name="purchase_order.execute_vendor_followup")
def execute_vendor_followup_action_task(action_id: int):
    """
    Celery task to execute a vendor follow-up action.
    """
    try:
        action = VendorFollowUpAction.objects.get(id=action_id)
        return execute_vendor_followup_action(action)
    except VendorFollowUpAction.DoesNotExist:
        return {"success": False, "error": "Action not found"}


def propose_vendor_followup(po: Order):
    """
    Propose a vendor follow-up for a stale PO.
    Creates a VendorFollowUpAction in 'proposed' state for Jana to review.
    """
    vendor = po.vendor

    if vendor.followup_channel_preference == "phone":
        VendorFollowUpAction.objects.create(
            order=po,
            action_type=VendorFollowUpAction.ActionTypeChoices.SEND_SLACK,
            state=VendorFollowUpAction.StateChoices.PROPOSED,
            parameters={
                "channel": "#vendor-followups",
                "message": (
                    f"📞 {po.po_number} ({vendor.name}) hasn't confirmed in "
                    f"{po.days_since_sent} days. Vendor prefers phone calls."
                ),
                "related_po": po.id,
            },
        )
        return

    contact_name = vendor.primary_contact_name or "there"
    body = f"""Hi {contact_name},

Following up on {po.po_number} placed {po.placed_at.date()}. We haven't received confirmation yet — could you confirm receipt and provide an estimated ship date?

Items: {po.line_summary()}
Total: ${po.total}

Thanks,
Jana / LFB
"""

    VendorFollowUpAction.objects.create(
        order=po,
        action_type=VendorFollowUpAction.ActionTypeChoices.SEND_EMAIL,
        state=VendorFollowUpAction.StateChoices.PROPOSED,
        parameters={
            "to": vendor.primary_contact_email or vendor.email or "",
            "subject": f"Following up on {po.po_number} ({po.line_summary()[:40]})",
            "body": body,
            "in_reply_to": po.original_send_message_id,
            "related_po": po.id,
        },
    )

    VendorFollowup.objects.create(
        order=po,
        attempt_number=po.followup_attempts + 1,
        channel=VendorFollowup.ChannelChoices.EMAIL,
        content=body,
    )

    po.followup_attempts += 1
    po.save(update_fields=["followup_attempts"])


@shared_task(name="purchase_order.scan_stale_vendor_pos")
def scan_stale_vendor_pos():
    """
    Daily 9am scan. Find POs in 'sent' state past lead-time threshold
    without confirmation, and propose follow-ups.
    """
    today = timezone.now().date()

    stale_pos = Order.objects.filter(
        status=OrderStatusChoices.SENT,
    ).select_related("vendor")

    created_count = 0

    for po in stale_pos:
        if not po.placed_at:
            continue

        threshold = po.vendor.followup_threshold_days or 2
        days_since_placed = (today - po.placed_at.date()).days

        if days_since_placed < threshold:
            continue

        recent_followup = VendorFollowup.objects.filter(
            order=po,
            created_at__gte=timezone.now() - timedelta(days=threshold),
        ).exists()

        if recent_followup:
            continue

        propose_vendor_followup(po)
        created_count += 1

    return f"Created {created_count} vendor follow-up drafts"


@shared_task(name="purchase_order.update_ssactivewear_orders")
def update_ssactivewear_orders():
    """
    Sync unprocessed SS Activewear POs with the vendor API.
    Runs via Celery beat every 15 minutes.
    """
    from purchase_order.integrations.ssactivewear import SSActiveWearIntegration

    updated_orders = SSActiveWearIntegration().update_unprocessed_orders()
    return f"Updated {len(updated_orders)} SS Activewear orders"


@shared_task(name="purchase_order.notify_blind_ship_no_tracking")
def notify_blind_ship_no_tracking():
    """Ensure badge notifications are generated if a blind ship order lacks tracking after 5 days."""
    orders = Order.objects.filter(
        is_blind_shipping=True,
        tracking_number="",
        processed_at__isnull=True,
        order_date__gte=timezone.now() - timedelta(days=5),
    )
    to_create_badges = []
    for order in orders:
        if not Badge.objects.filter(
            content_type=ContentType.objects.get_for_model(order),
            object_id=order.id,
            rule_key="blind_ship_no_tracking",
            resolved_at__isnull=True,
        ).exists():
            to_create_badges.append(
                Badge(
                    content_type=ContentType.objects.get_for_model(order),
                    object_id=order.id,
                    rule_key="blind_ship_no_tracking",
                    resolution_method=BadgeResolutionMethod.HUMAN,
                    description=f"No tracking number for blind shipment PO-{order.code}. Follow up with vendor.",
                )
            )
    Badge.objects.bulk_create(to_create_badges)
    return f"Created {len(to_create_badges)} badge notifications"
