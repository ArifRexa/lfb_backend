"""
Badge Action Dispatcher.

Implements the "interactive badge" pattern: when a Badge appears, it carries
2-3 multiple-choice options. The user picks one, the dispatcher runs the
matching handler atomically, and the badge resolves.

Each handler:
  - Receives ``(badge, args)`` where ``args`` is the validated payload.
  - Performs its work inside a single ``transaction.atomic()`` (the wrapper
    in :func:`apply_option` opens the transaction).
  - Returns a JSON-serialisable result dict that gets written into the
    badge's ``resolution_note`` for audit.

If a handler raises, the transaction rolls back AND the badge stays open —
the user sees an error instead of a silently-broken state.

To register a new handler:
  1. Add a function with the signature ``(badge, args) -> dict``.
  2. Add it to the ``HANDLERS`` registry at the bottom of this file.
  3. Reference its name in the rule's ``options`` list in
     ``ai_agents/services/badge_rules.py``.
"""

import logging
from datetime import date, timedelta
from typing import Any, Dict, Tuple

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Handlers — Project (in-hands / start date)
# ---------------------------------------------------------------------------


def set_in_hands_date(badge, args):
    """Set Project.desired_due_date to the user-supplied date."""
    project = badge.parent_object
    new_date = _parse_date(args["date"])
    project.desired_due_date = new_date
    project.save(update_fields=["desired_due_date", "updated_at"])
    return {"action": "set_in_hands_date", "project_id": project.pk, "date": str(new_date)}


def use_estimated_end_date(badge, args):
    """Copy est_end_date into desired_due_date when the user accepts the estimate."""
    project = badge.parent_object
    if project.est_end_date is None:
        raise ValueError("Project has no est_end_date to copy from")
    project.desired_due_date = project.est_end_date
    project.save(update_fields=["desired_due_date", "updated_at"])
    return {
        "action": "use_estimated_end_date",
        "project_id": project.pk,
        "date": str(project.desired_due_date),
    }


def set_start_date(badge, args):
    project = badge.parent_object
    project.start_date = _parse_date(args["date"])
    project.save(update_fields=["start_date", "updated_at"])
    return {"action": "set_start_date", "project_id": project.pk, "date": str(project.start_date)}


def set_start_date_today(badge, args):
    project = badge.parent_object
    project.start_date = timezone.localdate()
    project.save(update_fields=["start_date", "updated_at"])
    return {"action": "set_start_date_today", "project_id": project.pk, "date": str(project.start_date)}


# ---------------------------------------------------------------------------
# Handlers — Task (link PO / CO)
# ---------------------------------------------------------------------------


def link_existing_po(badge, args):
    from purchase_order.models import Order as PurchaseOrder

    task = badge.parent_object
    po = PurchaseOrder.objects.get(pk=args["po_id"])
    task.purchase_order = po
    task.save(update_fields=["purchase_order", "updated_at"])
    return {"action": "link_existing_po", "task_id": task.pk, "po_id": po.pk}


def link_existing_co(badge, args):
    from client.models import Order as ClientOrder

    task = badge.parent_object
    co = ClientOrder.objects.get(pk=args["co_id"])
    task.customer_order = co
    task.save(update_fields=["customer_order", "updated_at"])
    return {"action": "link_existing_co", "task_id": task.pk, "co_id": co.pk}


def set_task_assignee(badge, args):
    """TSK-001: assign a user to the task."""
    task = badge.parent_object
    task.assignee_id = int(args["assignee_id"])
    task.save(update_fields=["assignee", "updated_at"])
    return {
        "action": "set_task_assignee",
        "task_id": task.pk,
        "assignee_id": task.assignee_id,
    }


def set_task_due_date(badge, args):
    """TSK-002: set ``Task.due_at`` from the user-supplied date."""
    from datetime import datetime, time
    from django.utils.timezone import make_aware

    task = badge.parent_object
    new_date = _parse_date(args["date"])
    task.due_at = make_aware(datetime.combine(new_date, time(23, 59)))
    task.save(update_fields=["due_at", "updated_at"])
    return {
        "action": "set_task_due_date",
        "task_id": task.pk,
        "due_at": task.due_at.isoformat(),
    }


def set_task_description(badge, args):
    """TSK-009: fill in a task's description."""
    task = badge.parent_object
    task.description = args.get("description", "").strip()
    task.save(update_fields=["description", "updated_at"])
    return {"action": "set_task_description", "task_id": task.pk}


def confirm_task_estimate(badge, args):
    """B22: assignee confirms the original estimate is still valid."""
    return {"action": "confirm_task_estimate", "task_id": badge.parent_object.pk}


def revise_task_estimated_hours(badge, args):
    """B22: update Task.estimated_hours from badge resolution."""
    from decimal import Decimal, InvalidOperation

    task = badge.parent_object
    raw = args.get("estimated_hours")
    try:
        hours = Decimal(str(raw))
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("estimated_hours must be a number") from exc
    if hours <= 0:
        raise ValueError("estimated_hours must be greater than zero")
    task.estimated_hours = hours
    task.save(update_fields=["estimated_hours", "updated_at"])
    return {
        "action": "revise_task_estimated_hours",
        "task_id": task.pk,
        "estimated_hours": float(hours),
    }


def mark_task_blocked(badge, args):
    """B22: mark the task blocked (capacity may still count unless block_frees_capacity)."""
    from project.constants import TaskStatusChoices

    task = badge.parent_object
    task.status = TaskStatusChoices.BLOCKED
    task.save(update_fields=["status", "updated_at"])
    return {"action": "mark_task_blocked", "task_id": task.pk}


# ---------------------------------------------------------------------------
# Handlers — Project structural fixes
# ---------------------------------------------------------------------------


def set_project_due_date(badge, args):
    """PRJ-004: set ``Project.desired_due_date``."""
    project = badge.parent_object
    project.desired_due_date = _parse_date(args["date"])
    project.save(update_fields=["desired_due_date", "updated_at"])
    return {
        "action": "set_project_due_date",
        "project_id": project.pk,
        "date": str(project.desired_due_date),
    }


def assign_project_owner(badge, args):
    """PRJ-009: add a User to ``project.assignees`` (M2M)."""
    project = badge.parent_object
    project.assignees.add(int(args["assignee_id"]))
    return {
        "action": "assign_project_owner",
        "project_id": project.pk,
        "assignee_id": int(args["assignee_id"]),
    }


def set_project_client(badge, args):
    """PRJ-001: write ``Project.client_id``."""
    project = badge.parent_object
    project.client_id = int(args["client_id"])
    project.save(update_fields=["client_id", "updated_at"])
    return {
        "action": "set_project_client",
        "project_id": project.pk,
        "client_id": project.client_id,
    }


# ---------------------------------------------------------------------------
# Handlers — Purchase Order structural fixes
# ---------------------------------------------------------------------------


def set_po_vendor(badge, args):
    """PO-001: write ``vendor_id`` on a purchase order."""
    po = badge.parent_object
    po.vendor_id = int(args["vendor_id"])
    po.save(update_fields=["vendor", "updated_at"])
    return {"action": "set_po_vendor", "po_id": po.pk, "vendor_id": po.vendor_id}


def set_po_due_date(badge, args):
    """PO-009: set the expected delivery date on a PO."""
    po = badge.parent_object
    po.due_date = _parse_date(args["date"])
    po.save(update_fields=["due_date", "updated_at"])
    return {"action": "set_po_due_date", "po_id": po.pk, "due_date": str(po.due_date)}


# ---------------------------------------------------------------------------
# Handlers — Client Order structural fixes
# ---------------------------------------------------------------------------


def set_co_ship_to_address(badge, args):
    """CO-001: write ship_to_address_id on the customer order."""
    co = badge.parent_object
    co.ship_to_address_id = int(args["address_id"])
    co.save(update_fields=["ship_to_address_id", "updated_at"])
    return {
        "action": "set_co_ship_to_address",
        "co_id": co.pk,
        "address_id": co.ship_to_address_id,
    }


# ---------------------------------------------------------------------------
# Handlers — Product / inventory fixes
# ---------------------------------------------------------------------------


def set_product_supplier(badge, args):
    """INV-P-003 / INV-P-008: assign a supplier to the product."""
    product = badge.parent_object
    product.supplier_id = int(args["supplier_id"])
    product.save(update_fields=["supplier", "updated_at"])
    return {
        "action": "set_product_supplier",
        "product_id": product.pk,
        "supplier_id": product.supplier_id,
    }


def set_product_unit_cost(badge, args):
    """INV-P-004: set the unit_cost on a product."""
    from decimal import Decimal

    product = badge.parent_object
    product.unit_cost = Decimal(str(args["unit_cost"]))
    product.save(update_fields=["unit_cost", "updated_at"])
    return {
        "action": "set_product_unit_cost",
        "product_id": product.pk,
        "unit_cost": str(product.unit_cost),
    }


def set_product_sku(badge, args):
    """INV-P-006: set the SKU on a product."""
    product = badge.parent_object
    product.sku = args["sku"].strip()
    product.save(update_fields=["sku", "updated_at"])
    return {"action": "set_product_sku", "product_id": product.pk, "sku": product.sku}


# ---------------------------------------------------------------------------
# Handlers — Bill / Invoice
# ---------------------------------------------------------------------------


def link_bill_to_co(badge, args):
    from client.models import Order as ClientOrder

    bill = badge.parent_object
    co = ClientOrder.objects.get(pk=args["co_id"])
    bill.order = co
    bill.save(update_fields=["order", "updated_at"])
    return {"action": "link_bill_to_co", "bill_id": bill.pk, "co_id": co.pk}


def set_billing_address(badge, args):
    """INV-005: write the billing_address_id on the invoice."""
    bill = badge.parent_object
    bill.billing_address_id = int(args["address_id"])
    bill.save(update_fields=["billing_address_id", "updated_at"])
    return {
        "action": "set_billing_address",
        "bill_id": bill.pk,
        "address_id": bill.billing_address_id,
    }


def set_invoice_client(badge, args):
    """INV-002: assign client_id on the invoice."""
    bill = badge.parent_object
    bill.client_id = int(args["client_id"])
    bill.save(update_fields=["client_id", "updated_at"])
    return {
        "action": "set_invoice_client",
        "bill_id": bill.pk,
        "client_id": bill.client_id,
    }


def finalize_invoice(badge, args):
    """INV-008: flip a stale draft to ``sent`` status."""
    bill = badge.parent_object
    bill.status = "sent"
    bill.save(update_fields=["status", "updated_at"])
    return {"action": "finalize_invoice", "bill_id": bill.pk, "new_status": "sent"}


# ---------------------------------------------------------------------------
# Handlers — Order (CO/PO) lifecycle
# ---------------------------------------------------------------------------


def cancel_order(badge, args):
    """Cancel either a Client Order or a Purchase Order via its status."""
    order = badge.parent_object
    order.status = "cancelled"
    order.save(update_fields=["status", "updated_at"])
    return {"action": "cancel_order", "order_id": order.pk, "type": order._meta.label}


# Frontend route templates per (app_label, model). The FE reads `navigate_to`
# from the apply-option result and pushes the user to the right edit page;
# once they save, the post_save signal re-evaluates the rule and the badge
# auto-resolves on its own.
_EDITOR_ROUTES = {
    ("billing", "bill"):       "/billing/invoices/{id}",
    ("client", "order"):       "/orders/customer/{id}",
    ("purchase_order", "order"): "/orders/purchase/{id}",
    ("project", "project"):    "/projects/{id}",
    ("project", "task"):       "/tasks/{id}",
    ("client", "shipment"):    "/shipments/{id}",
    ("inventory", "product"):  "/inventory/products/{id}",
    ("client", "clientprofile"): "/clients/{id}",
    ("purchase_order", "vendor"): "/vendors/{id}",
    ("quoting", "quote"):      "/quotes/{id}",
    ("project", "projectproposal"): "/proposals/{id}",
    ("project", "opportunity"): "/opportunities/{id}",
    ("social", "contentitem"): "/social/content/{id}",
    ("social", "conceptbatch"): "/social/concepts/{id}",
    ("social", "shoot"):       "/social/shoots/{id}",
}


def open_in_editor(badge, args):
    """No backend mutation — UI-only marker that the user has opened the
    record to fix it manually. Resolving the badge here would be premature
    (the data gap still exists), so we leave the badge open. The
    ``navigate_to`` URL tells the FE which page to push so the user can
    actually fix the data. Once they save, the post_save signal
    auto-resolves the badge."""
    ct = badge.content_type
    route_template = _EDITOR_ROUTES.get((ct.app_label, ct.model))
    navigate_to = (
        route_template.format(id=badge.object_id) if route_template else None
    )
    return {
        "action": "open_in_editor",
        "object_type": ct.model,
        "object_id": badge.object_id,
        "navigate_to": navigate_to,
        "_keep_badge_open": True,  # special flag — see apply_option
    }


def mark_reviewed(badge, args):
    """The user confirms the data is acceptable as-is. Just resolve."""
    return {"action": "mark_reviewed"}


# ---------------------------------------------------------------------------
# Handlers — ProjectProposal lifecycle
# ---------------------------------------------------------------------------


def mark_proposal_lost(badge, args):
    proposal = badge.parent_object
    proposal.status = "lost"
    proposal.save(update_fields=["status", "updated_at"])
    return {"action": "mark_proposal_lost", "proposal_id": proposal.pk}


def archive_proposal(badge, args):
    proposal = badge.parent_object
    proposal.status = "archived"
    proposal.save(update_fields=["status", "updated_at"])
    return {"action": "archive_proposal", "proposal_id": proposal.pk}


# ---------------------------------------------------------------------------
# Handlers — generic defer / snooze / "ask Bravo"
# ---------------------------------------------------------------------------


def defer_badge(badge, args):
    """Flag for review later — resolves the badge with a note. Re-evaluation
    on the next save will re-create it if the underlying gap still exists."""
    reason = args.get("reason", "deferred for review")
    return {"action": "defer_badge", "reason": reason}


def review_my_time(badge, args):
    """Navigate to the time tracker; badge auto-resolves on page visit."""
    return {
        "action": "review_my_time",
        "navigate_to": "/time-tracker",
        "_keep_badge_open": True,
    }


# ---------------------------------------------------------------------------
# Badge-1 — Time / Email Mismatch
# ---------------------------------------------------------------------------


def _merge_resolution_data(badge, payload: dict) -> None:
    merged = {**(badge.resolution_data or {}), **payload}
    badge.resolution_data = merged
    badge.save(update_fields=["resolution_data", "updated_at"])


def mismatch_time_correct(badge, args):
    """Time is correct — internal work."""
    _merge_resolution_data(badge, {"action": "time_correct_internal"})
    return {"action": "time_correct_internal"}


def mismatch_wrong_project(badge, args):
    """Logged time is on the wrong project."""
    _merge_resolution_data(badge, {"action": "wrong_project"})
    return {"action": "wrong_project"}


def mismatch_offline(badge, args):
    """Offline communication happened."""
    _merge_resolution_data(badge, {"action": "offline_communication"})
    return {"action": "offline_communication"}


def mismatch_needs_investigation(badge, args):
    """Escalate to Andy; badge stays open."""
    from django.contrib.auth import get_user_model

    from ai_agents.services.badge_rules import OWNER_ROLE_MAP

    User = get_user_model()
    target_role = OWNER_ROLE_MAP.get("owner")
    andy = User.objects.filter(role=target_role, is_active=True).first() if target_role else None
    badge.escalated = True
    badge.escalated_at = timezone.now()
    badge.escalated_to = andy
    badge.save(update_fields=["escalated", "escalated_at", "escalated_to", "updated_at"])
    _merge_resolution_data(badge, {"action": "needs_investigation", "escalated_to_id": getattr(andy, "pk", None)})
    return {
        "action": "needs_investigation",
        "escalated_to_id": getattr(andy, "pk", None),
        "_keep_badge_open": True,
    }


# ---------------------------------------------------------------------------
# Badge-3 — Warehouse burnout
# ---------------------------------------------------------------------------


def burnout_monitoring(badge, args):
    """Temporary monitoring — snooze 3 days."""
    until = timezone.now() + timedelta(days=3)
    badge.snoozed_until = until
    badge.snooze_count = (badge.snooze_count or 0) + 1
    badge.save(update_fields=["snoozed_until", "snooze_count", "updated_at"])
    _merge_resolution_data(badge, {"action": "burnout_monitoring", "snoozed_until": until.isoformat()})
    return {
        "action": "burnout_monitoring",
        "snoozed_until": until.isoformat(),
        "_keep_badge_open": True,
    }


def burnout_redistributed(badge, args):
    _merge_resolution_data(badge, {"action": "burnout_redistributed"})
    return {"action": "burnout_redistributed"}


def burnout_added_help(badge, args):
    _merge_resolution_data(badge, {"action": "burnout_added_help"})
    return {"action": "burnout_added_help"}


def burnout_adjusted_deliveries(badge, args):
    _merge_resolution_data(badge, {"action": "burnout_adjusted_deliveries"})
    return {"action": "burnout_adjusted_deliveries"}


def burnout_suppress_until(badge, args):
    until = _parse_date(args["until"])
    _merge_resolution_data(
        badge,
        {"action": "burnout_suppress_until", "suppress_until": str(until)},
    )
    return {"action": "burnout_suppress_until", "suppress_until": str(until)}


def batch_resolve_vertical_badges(user, badge_ids, vertical: str):
    """Apply the same vertical chip to multiple open vertical badges."""
    from ai_agents.models import Badge
    from ai_agents.services.audit_actions import resolve_set_vertical
    from project.task_vertical import BADGE4_VERTICAL_CHIPS

    valid_verticals = {key for key, _label in BADGE4_VERTICAL_CHIPS}
    if vertical not in valid_verticals:
        raise ValueError(
            f"Invalid vertical '{vertical}'. Valid values: {sorted(valid_verticals)}"
        )

    if not badge_ids:
        raise ValueError("badge_ids is empty")

    allowed_rule_keys = {"task_unassigned_vertical", "audit_unassigned_vertical"}
    resolved_ids = []
    skipped = []

    with transaction.atomic():
        badges = list(
            Badge.objects.filter(id__in=badge_ids).select_related("content_type")
        )
        found_ids = {badge.id for badge in badges}
        for badge_id in badge_ids:
            if badge_id not in found_ids:
                skipped.append({"badge_id": badge_id, "reason": "not found"})

        for badge in badges:
            if badge.is_resolved:
                skipped.append({"badge_id": badge.id, "reason": "already resolved"})
                continue
            if badge.rule_key not in allowed_rule_keys:
                skipped.append({
                    "badge_id": badge.id,
                    "reason": f"unsupported rule_key={badge.rule_key}",
                })
                continue
            if badge.owner_id != user.id and not badge.routed_to.filter(id=user.id).exists():
                skipped.append({"badge_id": badge.id, "reason": "not authorized"})
                continue

            resolve_set_vertical(badge, {"vertical": vertical})
            badge.resolve(
                method="human",
                note=f"batch vertical={vertical}",
            )
            resolved_ids.append(badge.id)

    return {
        "resolved_count": len(resolved_ids),
        "resolved_ids": resolved_ids,
        "skipped": skipped,
        "vertical": vertical,
    }


def snooze_badge(badge, args):
    """Snooze a badge for N days.

    The badge stays OPEN (not resolved) so the engine's duplicate-guard
    prevents re-creation during the snooze window. It disappears from the
    active queue until ``snoozed_until`` expires, at which point it becomes
    visible again without any re-creation needed.
    """
    days = int(args.get("days", 7))
    until = timezone.now() + timedelta(days=days)
    badge.snoozed_until = until
    badge.save(update_fields=["snoozed_until", "updated_at"])
    return {
        "action": "snooze_badge",
        "days": days,
        "until": until.isoformat(),
        "_keep_badge_open": True,
    }


def request_via_bravo(badge, args):
    """User picked "Ask Bravo to handle this".

    Hands off to the rule's ``recommended_agent`` (e.g. ``billing_management``
    for invoice badges, ``task_management`` for task badges, etc.). The
    destination agent uses its own tools to gather context and apply the
    fix; once the underlying data is saved, the post_save signal
    auto-resolves this badge.

    The handler does NOT resolve the badge here — it must stay open until
    the agent actually fixes the data. The orchestrator picks up the
    ``_delegate_to`` marker and routes the next conversation turn to that
    agent, with a system message describing what to fix.
    """
    from ai_agents.services.badge_rules import get_rule_metadata

    meta = get_rule_metadata(badge.rule_key)
    target_agent = meta.get("recommended_agent")
    parent = badge.parent_object
    parent_label = (
        f"{badge.content_type.app_label}.{badge.content_type.model} #{badge.object_id}"
    )
    parent_str = str(parent) if parent else parent_label

    # Build a focused brief for the destination agent.
    delegation_message = (
        f"Please resolve badge #{badge.pk}: {badge.description}. "
        f"Affected record: {parent_label} ({parent_str}). "
        f"Rule key: {badge.rule_key}. "
        f"Use your tools to fix the underlying data — the badge will "
        f"auto-resolve once the condition clears on save."
    )

    return {
        "action": "request_via_bravo",
        "rule_key": badge.rule_key,
        "badge_id": badge.pk,
        "delegate_to": target_agent,           # picked up by the orchestrator
        "delegation_message": delegation_message,
        "parent": {
            "app": badge.content_type.app_label,
            "model": badge.content_type.model,
            "id": badge.object_id,
            "str": parent_str,
        },
        "_keep_badge_open": True,  # do NOT resolve — wait for the actual fix
    }


# ---------------------------------------------------------------------------
# Email routing handlers
# ---------------------------------------------------------------------------


def route_email_to_project(badge, args: dict) -> dict:
    """Manually route an unrouted email to a project. Creates SenderProjectMapping for learning."""
    from project.models import Project
    from integration.models.gmail import (
        GmailEmail, SenderProjectMapping, RoutingStatus, RoutingStrategy, MappingConfidence,
    )

    project_id = args.get("project_id")
    if not project_id:
        return {"error": "project_id is required", "_keep_badge_open": True}

    try:
        project = Project.objects.get(pk=project_id)
    except Project.DoesNotExist:
        return {"error": f"Project {project_id} not found", "_keep_badge_open": True}

    email = badge.parent_object
    email.project = project
    email.routing_status = RoutingStatus.MANUALLY_ROUTED
    email.routing_strategy = RoutingStrategy.MANUAL
    email.processed_by = badge.owner
    email.save(update_fields=[
        "project", "routing_status", "routing_strategy", "processed_by",
    ])

    # Learn: create SenderProjectMapping
    sender = (email.sender_email or "").lower()
    if sender:
        domain = sender.split("@")[-1] if "@" in sender else ""
        SenderProjectMapping.objects.get_or_create(
            sender_email=sender,
            project=project,
            defaults={
                "sender_domain": domain,
                "client": email.client,
                "confidence": MappingConfidence.MANUAL,
                "mapped_by": badge.owner,
            },
        )

    # Queue AI digest
    from integration.tasks import process_email_with_ai_task
    process_email_with_ai_task.delay(email.pk)

    return {"routed_to": project.name, "project_id": project.pk}


def dismiss_email(badge, args: dict) -> dict:
    """Dismiss an unrouted email — not relevant to any project."""
    from integration.models.gmail import RoutingStatus

    email = badge.parent_object
    email.routing_status = RoutingStatus.DISMISSED
    email.processed_by = badge.owner
    email.save(update_fields=["routing_status", "processed_by"])
    return {"dismissed": True}


def create_opportunity_from_fireflies_prospect(badge, args: dict) -> dict:
    """A9 — accept structured Fireflies prospect opportunity offer."""
    meeting = badge.source_meeting
    if meeting is None:
        return {"error": "Badge has no source meeting"}
    from integration.services.fireflies_opportunity_intake import (
        accept_prospect_opportunity_offer,
    )

    client_id = args.get("client_id")
    if not client_id:
        raise ValueError("client_id is required")
    result = accept_prospect_opportunity_offer(
        meeting,
        client_id=int(client_id),
        title=args.get("title"),
        intake_answers=args.get("intake_answers") or {},
    )
    if result.get("success"):
        badge.resolve(
            method="bravo",
            note=f"Opportunity #{result.get('opportunity_id')} created from meeting",
        )
    return result


def retry_email_digest(badge, args: dict) -> dict:
    """Re-queue AI processing for an email that failed digest."""
    from integration.tasks import process_email_with_ai_task

    email = badge.parent_object
    process_email_with_ai_task.delay(email.pk)
    return {"retried": True, "email_id": email.pk}


# ---------------------------------------------------------------------------
# Registry + dispatcher
# ---------------------------------------------------------------------------


HANDLERS = {
    # Project
    "set_in_hands_date": set_in_hands_date,
    "use_estimated_end_date": use_estimated_end_date,
    "set_start_date": set_start_date,
    "set_start_date_today": set_start_date_today,
    "set_project_due_date": set_project_due_date,
    "set_project_client": set_project_client,
    "assign_project_owner": assign_project_owner,
    # Task
    "link_existing_po": link_existing_po,
    "link_existing_co": link_existing_co,
    "set_task_assignee": set_task_assignee,
    "set_task_due_date": set_task_due_date,
    "set_task_description": set_task_description,
    "confirm_task_estimate": confirm_task_estimate,
    "revise_task_estimated_hours": revise_task_estimated_hours,
    "mark_task_blocked": mark_task_blocked,
    "create_opportunity_from_fireflies_prospect": create_opportunity_from_fireflies_prospect,
    # Bill / Invoice
    "link_bill_to_co": link_bill_to_co,
    "set_billing_address": set_billing_address,
    "set_invoice_client": set_invoice_client,
    "finalize_invoice": finalize_invoice,
    # Orders
    "cancel_order": cancel_order,
    "set_po_vendor": set_po_vendor,
    "set_po_due_date": set_po_due_date,
    "set_co_ship_to_address": set_co_ship_to_address,
    # Product / Inventory
    "set_product_supplier": set_product_supplier,
    "set_product_unit_cost": set_product_unit_cost,
    "set_product_sku": set_product_sku,
    # Generic
    "open_in_editor": open_in_editor,
    "mark_reviewed": mark_reviewed,
    "mark_proposal_lost": mark_proposal_lost,
    "archive_proposal": archive_proposal,
    "defer_badge": defer_badge,
    "review_my_time": review_my_time,
    "mismatch_time_correct": mismatch_time_correct,
    "mismatch_wrong_project": mismatch_wrong_project,
    "mismatch_offline": mismatch_offline,
    "mismatch_needs_investigation": mismatch_needs_investigation,
    "burnout_monitoring": burnout_monitoring,
    "burnout_redistributed": burnout_redistributed,
    "burnout_added_help": burnout_added_help,
    "burnout_adjusted_deliveries": burnout_adjusted_deliveries,
    "burnout_suppress_until": burnout_suppress_until,
    "snooze_badge": snooze_badge,
    "request_via_bravo": request_via_bravo,
    # Email routing
    "route_email_to_project": route_email_to_project,
    "dismiss_email": dismiss_email,
    "retry_email_digest": retry_email_digest,
}

# Late import: add audit-specific handlers into the same registry so
# apply_option() finds them by key name. Placed after the dict definition
# to avoid circular imports at module-load time.
def _load_audit_handlers():
    try:
        from ai_agents.services.audit_actions import HANDLERS as AUDIT_HANDLERS
        for key, fn in AUDIT_HANDLERS.items():
            if key not in HANDLERS:
                HANDLERS[key] = fn
    except Exception:
        pass

_load_audit_handlers()
del _load_audit_handlers


def _parse_date(value):
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _validate_args(option: Dict[str, Any], args: Dict[str, Any]) -> str:
    """Return error message string, or "" if args satisfy the option's schema."""
    schema = option.get("args_schema") or []
    args = args or {}
    for field in schema:
        name = field["name"]
        if field.get("required") and (name not in args or args[name] in (None, "")):
            return f"Missing required argument: {name}"
    return ""


def apply_option(badge, option_key: str, args: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
    """Apply a chosen option to the badge.

    Returns ``(success, result_or_None, error_message_or_empty)``.

    On success the badge is resolved with method="human" and a
    machine-readable note. On failure the badge stays open so the user
    can pick another option.
    """
    from ai_agents.services.badge_rules import get_options_for_rule

    if badge.is_resolved:
        return False, None, "Badge is already resolved"

    options = get_options_for_rule(badge.rule_key, badge=badge)
    matched = next((o for o in options if o["key"] == option_key), None)
    if matched is None:
        valid_keys = [o["key"] for o in options]
        return (
            False,
            None,
            (
                f"Option '{option_key}' is not valid for rule "
                f"'{badge.rule_key}'. Valid options are: "
                f"{valid_keys or '[]'}. Call get_badge_options(badge_id="
                f"{badge.pk}) to see the full schema for each."
            ),
        )

    err = _validate_args(matched, args)
    if err:
        return False, None, err

    handler = HANDLERS.get(matched["handler"])
    if handler is None:
        return False, None, f"Handler '{matched['handler']}' is not registered"

    try:
        with transaction.atomic():
            result = handler(badge, args or {})
            keep_open = bool(result.pop("_keep_badge_open", False))
            if not keep_open:
                badge.resolve(
                    method="human",
                    note=f"option={option_key}; result={result}",
                    manual_dismiss=bool(matched.get("manual_dismiss", False)),
                )
        return True, result, ""
    except Exception as exc:
        logger.exception(
            "Badge action failed: badge=%s option=%s rule=%s",
            badge.pk, option_key, badge.rule_key,
        )
        return False, None, f"Action failed: {exc}"
