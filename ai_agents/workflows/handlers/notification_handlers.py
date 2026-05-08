"""
Deterministic handlers for the send_notification and scope_alert workflows.

send_notification — pushes an in-app notification to one or more recipients.
scope_alert — fires a scoped (project/order/client) internal alert with no HITL.
"""

import logging

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# send_notification
# ---------------------------------------------------------------------------


def build_notification_preview(workflow_state: dict) -> dict:
    """Format a preview showing recipients and message before delivery."""
    entities = workflow_state.get("collected_entities", {})

    recipients = entities.get("recipient_ids", [])
    title = entities.get("title", "")
    body = entities.get("body", entities.get("message", ""))
    notification_type = entities.get("notification_type", "INFO")

    preview = {
        "recipients_count": len(recipients),
        "recipient_ids": recipients,
        "title": title,
        "body": body,
        "notification_type": notification_type,
    }

    return {
        **workflow_state,
        "draft_payload": {**workflow_state.get("draft_payload", {}), **preview},
    }


def execute_send_notification(workflow_state: dict) -> dict:
    """
    Create Notification rows in DB for each recipient.

    Uses the existing Notification model from the notification app.
    """
    from notification.models import Notification  # noqa

    entities = workflow_state.get("collected_entities", {})
    recipient_ids = entities.get("recipient_ids", [])
    title = entities.get("title", "Bravo Alert")
    body = entities.get("body", entities.get("message", ""))
    notification_type = entities.get("notification_type", "INFO")

    if not recipient_ids:
        return {
            **workflow_state,
            "execution_result": {"success": False, "error": "No recipients specified."},
        }

    from user.models import User  # noqa

    try:
        recipients = list(User.objects.filter(id__in=recipient_ids))
        Notification.add_notification(
            title=title,
            message=body,
            recipients=recipients,
            notification_type=notification_type if notification_type else None,
        )
        created = len(recipients)
        errors = []
    except Exception as exc:
        logger.exception("send_notification: delivery failed")
        return {
            **workflow_state,
            "execution_result": {"success": False, "error": str(exc)},
        }

    return {
        **workflow_state,
        "execution_result": {
            "success": created > 0,
            "sent": created,
            "failed": len(recipient_ids) - created,
            "errors": errors,
        },
    }


# ---------------------------------------------------------------------------
# scope_alert
# ---------------------------------------------------------------------------


def execute_scope_alert(workflow_state: dict) -> dict:
    """
    Fire an internal scoped alert (no HITL) via the notification model.

    Scope comes from the session's focus context or from collected_entities:
    - scope_type: project | order | client | task
    - scope_id: the entity primary key
    """
    from notification.models import Notification  # noqa

    entities = workflow_state.get("collected_entities", {})
    scope_type = (entities.get("scope_type") or "").lower()
    scope_id = entities.get("scope_id")
    message = entities.get("message", "")
    alert_level = entities.get("alert_level", "INFO").upper()

    # Resolve recipients from scope — fall back to admins if scope unknown
    recipient_ids: list[int] = []
    try:
        if scope_type == "project":
            from project.models import Project  # noqa

            project = Project.objects.select_related("created_by").get(id=scope_id)
            candidate_ids = {project.created_by_id}
            if hasattr(project, "assignees"):
                candidate_ids |= set(project.assignees.values_list("id", flat=True))
            recipient_ids = list(candidate_ids)
        elif scope_type == "client":
            from client.models import Client  # noqa

            client = Client.objects.select_related("created_by").get(id=scope_id)
            recipient_ids = [client.created_by_id]
        elif scope_type in ("order", "co"):
            from project.models import ClientOrder  # noqa

            order = ClientOrder.objects.select_related("created_by").get(id=scope_id)
            recipient_ids = [order.created_by_id]
        else:
            from user.models import User  # noqa

            recipient_ids = list(
                User.objects.filter(role__in=["ADMIN", "OWNER"], is_active=True).values_list("id", flat=True)[:5]
            )
    except Exception as exc:
        logger.warning("scope_alert: recipient resolution failed — %s", exc)

    from user.models import User  # noqa

    user_objs = list(User.objects.filter(id__in=recipient_ids))
    created = 0
    try:
        Notification.add_notification(
            title=f"Bravo {alert_level}",
            message=message,
            recipients=user_objs,
        )
        created = len(user_objs)
    except Exception as exc:
        logger.warning("scope_alert: notification failed — %s", exc)

    return {
        **workflow_state,
        "execution_result": {
            "success": True,
            "scope": f"{scope_type}:{scope_id}",
            "alerts_sent": created,
        },
    }
