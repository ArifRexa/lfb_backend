"""
CO (Client Order) Intake Workflow Handlers.

Deterministic handlers for the workflow engine:
- execute_create_co: Create CO from confirmed data
- check_co_activation: Check if CO can be activated (all blocking badges resolved)
- execute_activate_co: Move CO from Draft (pending) to Active (confirmed)
"""

import logging

from client.models import Order
from client.constants import OrderStatusChoices

logger = logging.getLogger(__name__)


def execute_create_co(workflow_state: dict) -> dict:
    """
    Create CO (client.Order) from workflow-confirmed data.

    Expects workflow_state to contain confirmed_data with:
    - client_id (required)
    - project_id (required)
    - source_email_id / source_fireflies_id / source_slack_message_id (optional)
    - extraction_summary, confidence, ambiguities (optional)
    """
    from ai_agents.services.badge_rules import BadgeRulesEngine

    data = workflow_state.get("confirmed_data", {})

    client_id = data.get("client_id")
    project_id = data.get("project_id")

    if not client_id or not project_id:
        return {"error": "client_id and project_id are required to create a CO."}

    # Build source kwargs
    source_kwargs = {}
    if data.get("source_email_id"):
        from integration.models import GmailEmail
        source_kwargs["source_email"] = GmailEmail.objects.filter(
            id=data["source_email_id"]
        ).first()
    if data.get("source_fireflies_id"):
        from integration.models import FirefliesMeeting
        source_kwargs["source_fireflies"] = FirefliesMeeting.objects.filter(
            id=data["source_fireflies_id"]
        ).first()
    if data.get("source_slack_message_id"):
        from integration.models import SlackMessage
        source_kwargs["source_slack_message"] = SlackMessage.objects.filter(
            id=data["source_slack_message_id"]
        ).first()

    order = Order.objects.create(
        client_id=client_id,
        project_id=project_id,
        status=OrderStatusChoices.PENDING,
        is_ai_generated=data.get("is_ai_generated", True),
        ai_processing_notes={
            "confidence": data.get("confidence", "medium"),
            "extraction_summary": data.get("extraction_summary", ""),
            "ambiguities": data.get("ambiguities", []),
        },
        **source_kwargs,
    )

    # Evaluate badge rules
    try:
        BadgeRulesEngine().evaluate_object(order)
    except Exception:
        logger.exception("Badge evaluation failed for CO %s", order.pk)

    return {
        "success": True,
        "order_id": order.id,
        "order_code": order.code,
        "status": order.status,
        "message": f"CO #{order.code} created in Draft (pending) status.",
    }


def check_co_activation(workflow_state: dict) -> dict:
    """
    Check if a CO can be activated (Draft → Active).
    Returns badge status and whether activation is allowed.
    """
    from ai_agents.services.badge_rules import BadgeRulesEngine

    order_id = workflow_state.get("order_id")
    if not order_id:
        return {"error": "order_id is required."}

    try:
        order = Order.objects.get(id=order_id)
    except Order.DoesNotExist:
        return {"error": f"Order {order_id} not found."}

    if order.status != OrderStatusChoices.PENDING:
        return {
            "error": f"Order is already in '{order.status}' status, not Draft (pending).",
        }

    engine = BadgeRulesEngine()
    can_activate = order.can_activate()
    blocking = engine.get_blocking_badges(order)

    result = {
        "order_id": order.id,
        "order_code": order.code,
        "can_activate": can_activate,
        "blocking_badges": [
            {"id": b.id, "description": b.description, "rule_key": b.rule_key}
            for b in blocking
        ],
    }

    if can_activate:
        result["message"] = f"CO #{order.code} is ready to activate. All requirements met."
    else:
        result["message"] = (
            f"CO #{order.code} has {len(blocking)} blocking badge(s) "
            f"that must be resolved before activation."
        )

    return result


def execute_activate_co(workflow_state: dict) -> dict:
    """Activate CO: move from Draft (pending) to Active (confirmed)."""
    order_id = workflow_state.get("order_id")
    if not order_id:
        return {"error": "order_id is required."}

    try:
        order = Order.objects.get(id=order_id)
    except Order.DoesNotExist:
        return {"error": f"Order {order_id} not found."}

    try:
        order.activate()
    except Exception as e:
        return {"error": str(e)}

    return {
        "success": True,
        "order_id": order.id,
        "order_code": order.code,
        "old_status": "pending",
        "new_status": order.status,
        "message": f"CO #{order.code} activated — now Active (confirmed). PO creation is now allowed.",
    }
