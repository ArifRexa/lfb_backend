"""
Audit Badge Resolution Action Handlers.

Implements all audit-specific resolution handlers referenced by audit_rules.py.
Each handler:
  - Receives (badge, args) where args is the validated payload
  - Performs work inside a transaction (managed by apply_option in badge_actions.py)
  - Returns a JSON-serialisable result dict
  - Writes structured outcome into badge.resolution_data for dedup

All handlers are also registered in audit_actions.HANDLERS for discoverability,
and imported into badge_actions.HANDLERS during audit API init.
"""

import logging
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Time parsing helper
# ---------------------------------------------------------------------------

def _parse_time_input(value: str) -> timedelta:
    """Parse free-form time input to timedelta. Rounds to nearest quarter-hour (ceiling).

    Accepts: "1:30", "1h 30m", "90m", "1.5", "0.75", "90 min", "1.5 hours"
    """
    value = (value or "").strip().lower().replace("hours", "h").replace("hour", "h").replace("min", "m")
    value = value.replace(" ", "")

    if "h" in value and "m" in value:
        parts = value.split("h")
        h = int(parts[0]) if parts[0] else 0
        m = int(parts[1].replace("m", "")) if parts[1].replace("m", "") else 0
        total_minutes = h * 60 + m
    elif "h" in value:
        h_part = value.replace("h", "")
        total_minutes = int(float(h_part) * 60)
    elif "m" in value:
        total_minutes = int(value.replace("m", ""))
    elif ":" in value:
        parts = value.split(":")
        total_minutes = int(parts[0]) * 60 + int(parts[1])
    else:
        total_minutes = int(float(value) * 60)

    # Ceiling to nearest quarter-hour (15 min)
    quarter_hours = (total_minutes + 14) // 15
    rounded_minutes = quarter_hours * 15
    return timedelta(minutes=rounded_minutes)


def _parse_date(value):
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


# ---------------------------------------------------------------------------
# Zero time resolution
# ---------------------------------------------------------------------------


def resolve_zero_time_enter(badge, args):
    """Enter actual time spent, rounded to quarter-hour ceiling."""
    task = badge.parent_object
    time_delta = _parse_time_input(args["time_input"])
    task.timer_elapsed = time_delta
    task.save(update_fields=["timer_elapsed", "updated_at"])

    badge.resolution_data = {
        "action": "time_entered",
        "hours": round(time_delta.total_seconds() / 3600, 2),
    }
    badge.save(update_fields=["resolution_data"])

    return {
        "action": "resolve_zero_time_enter",
        "task_id": task.pk,
        "hours": round(time_delta.total_seconds() / 3600, 2),
    }


def resolve_zero_time_confirm(badge, args):
    """Confirm 0:00 is correct for this task."""
    badge.resolution_data = {"action": "data_is_correct", "confirmed_zero": True}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_zero_time_confirm"}


# ---------------------------------------------------------------------------
# Verification (data is correct / not a duplicate)
# ---------------------------------------------------------------------------


def verify_data_correct(badge, args):
    """Mark this audit finding as verified — data is correct as-is."""
    badge.resolution_data = {"action": "data_is_correct"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "verify_data_correct"}


def verify_not_duplicate(badge, args):
    """Mark this as verified not-a-duplicate."""
    existing = badge.resolution_data or {}
    badge.resolution_data = {
        "action": "not_duplicate",
        "pair_ids": existing.get("pair_ids", []),
    }
    badge.save(update_fields=["resolution_data"])
    return {"action": "verify_not_duplicate"}


# ---------------------------------------------------------------------------
# Task lifecycle
# ---------------------------------------------------------------------------


def resolve_mark_complete(badge, args):
    """Mark an in-progress task as completed."""
    from project.constants import TaskStatusChoices
    task = badge.parent_object
    task.status = TaskStatusChoices.COMPLETED
    task.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "marked_complete"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_mark_complete", "task_id": task.pk}


def resolve_archive_task(badge, args):
    """Archive a task."""
    from project.constants import TaskStatusChoices
    task = badge.parent_object
    task.status = TaskStatusChoices.ARCHIVED
    task.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "archived"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_archive_task", "task_id": task.pk}


def resolve_close_subtasks(badge, args):
    """Close all open subtasks of a completed parent."""
    from project.constants import TaskStatusChoices
    task = badge.parent_object
    count = task.subtasks.exclude(
        status__in=[TaskStatusChoices.COMPLETED, TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED]
    ).update(status=TaskStatusChoices.COMPLETED, updated_at=timezone.now())
    badge.resolution_data = {"action": "closed_subtasks", "count": count}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_close_subtasks", "task_id": task.pk, "subtasks_closed": count}


def resolve_reopen_parent(badge, args):
    """Reopen a parent task that was marked complete prematurely."""
    from project.constants import TaskStatusChoices
    task = badge.parent_object
    task.status = TaskStatusChoices.IN_PROGRESS
    task.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "reopened_parent"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_reopen_parent", "task_id": task.pk}


def resolve_rename_task(badge, args):
    """Rename a task."""
    task = badge.parent_object
    new_name = args["new_name"].strip()
    old_name = task.name
    task.name = new_name
    task.save(update_fields=["name", "updated_at"])
    badge.resolution_data = {"action": "renamed", "old_name": old_name, "new_name": new_name}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_rename_task", "task_id": task.pk, "old_name": old_name, "new_name": new_name}


def resolve_duplicate(badge, args):
    """Keep current task, archive the duplicate."""
    from project.constants import TaskStatusChoices
    from project.models.task import Task
    dup_id = args.get("duplicate_of_id") or (badge.resolution_data or {}).get(
        "duplicate_task_id"
    )
    if not dup_id:
        raise ValueError("Duplicate task ID is required")
    try:
        dup = Task.objects.get(pk=dup_id)
        dup.status = TaskStatusChoices.ARCHIVED
        dup.save(update_fields=["status", "updated_at"])
        badge.resolution_data = {"action": "merged", "merged_into_id": badge.object_id, "archived_id": dup.pk}
        badge.save(update_fields=["resolution_data"])
        return {"action": "resolve_duplicate", "task_id": badge.object_id, "archived_id": dup.pk}
    except Task.DoesNotExist:
        raise ValueError(f"Task {dup_id} not found")


def resolve_duplicate_keep_other(badge, args):
    """Keep the other task and archive the task attached to this badge."""
    from project.constants import TaskStatusChoices

    task = badge.parent_object
    other_id = (badge.resolution_data or {}).get("duplicate_task_id")
    if not other_id:
        raise ValueError("Duplicate task ID is required")
    task.status = TaskStatusChoices.ARCHIVED
    task.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {
        "action": "merged",
        "merged_into_id": other_id,
        "archived_id": task.pk,
    }
    badge.save(update_fields=["resolution_data"])
    return {
        "action": "resolve_duplicate_keep_other",
        "task_id": other_id,
        "archived_id": task.pk,
    }


def resolve_set_vertical(badge, args):
    """Record a user-confirmed vertical for an ambiguous task."""
    from project.task_vertical import BADGE4_VERTICAL_CHIPS

    task = badge.parent_object
    vertical = args["vertical"]
    valid_verticals = {key for key, _label in BADGE4_VERTICAL_CHIPS}
    if vertical not in valid_verticals:
        raise ValueError(
            f"Invalid vertical '{vertical}'. Valid values: {sorted(valid_verticals)}"
        )
    badge.resolution_data = {"action": "set_vertical", "vertical": vertical}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_vertical", "task_id": task.pk, "vertical": vertical}


# ---------------------------------------------------------------------------
# Project actions
# ---------------------------------------------------------------------------


def resolve_set_billing_type(badge, args):
    """Set billing_type on a project."""
    project = badge.parent_object
    billing_type = args.get("billing_type", args.get("key", ""))
    if billing_type in ("set_retainer",):
        billing_type = "retainer"
    elif billing_type in ("set_hourly",):
        billing_type = "hourly"
    elif billing_type in ("set_project_based",):
        billing_type = "project_based"
    elif billing_type in ("set_out_of_scope",):
        billing_type = "out_of_scope"

    project.billing_type = billing_type
    project.save(update_fields=["billing_type", "updated_at"])
    badge.resolution_data = {"action": "set_billing_type", "billing_type": billing_type}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_billing_type", "project_id": project.pk, "billing_type": billing_type}


def resolve_set_project_start_date(badge, args):
    """Set start_date on a project."""
    project = badge.parent_object
    new_date = _parse_date(args["date"])
    project.start_date = new_date
    project.save(update_fields=["start_date", "updated_at"])
    badge.resolution_data = {"action": "set_start_date", "date": str(new_date)}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_project_start_date", "project_id": project.pk, "date": str(new_date)}


def resolve_set_project_end_date(badge, args):
    """Set est_end_date on a project."""
    project = badge.parent_object
    new_date = _parse_date(args["date"])
    project.est_end_date = new_date
    project.save(update_fields=["est_end_date", "updated_at"])
    badge.resolution_data = {"action": "set_end_date", "date": str(new_date)}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_project_end_date", "project_id": project.pk, "date": str(new_date)}


def resolve_mark_project_completed(badge, args):
    """Mark a project as completed."""
    from project.constants import ProjectStatusChoices
    project = badge.parent_object
    project.status = ProjectStatusChoices.COMPLETED
    project.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "marked_completed"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_mark_project_completed", "project_id": project.pk}


def resolve_archive_project(badge, args):
    """Archive a project."""
    from project.constants import ProjectStatusChoices
    project = badge.parent_object
    project.status = ProjectStatusChoices.ARCHIVED
    project.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "archived"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_archive_project", "project_id": project.pk}


def resolve_set_work_type(badge, args):
    """Set work_type on a project."""
    project = badge.parent_object
    work_type_id = args["work_type_id"]
    project.work_type_id = work_type_id
    project.save(update_fields=["work_type_id", "updated_at"])
    badge.resolution_data = {"action": "set_work_type", "work_type_id": work_type_id}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_work_type", "project_id": project.pk, "work_type_id": work_type_id}


def resolve_reassign_client(badge, args):
    """Reassign project to a different client."""
    project = badge.parent_object
    old_client_id = project.client_id
    project.client_id = args["client_id"]
    project.save(update_fields=["client_id", "updated_at"])
    badge.resolution_data = {"action": "reassigned_client", "old_client_id": old_client_id, "new_client_id": args["client_id"]}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_reassign_client", "project_id": project.pk, "client_id": args["client_id"]}


# ---------------------------------------------------------------------------
# Invoice actions
# ---------------------------------------------------------------------------


def resolve_set_sent_at_now(badge, args):
    """Set sent_at to now on an invoice."""
    bill = badge.parent_object
    bill.sent_at = timezone.now()
    bill.save(update_fields=["sent_at", "updated_at"])
    badge.resolution_data = {"action": "set_sent_at"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_sent_at_now", "bill_id": bill.pk}


def resolve_set_paid_at_now(badge, args):
    """Set paid_at to now on an invoice."""
    bill = badge.parent_object
    bill.paid_at = timezone.now()
    bill.save(update_fields=["paid_at", "updated_at"])
    badge.resolution_data = {"action": "set_paid_at"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_paid_at_now", "bill_id": bill.pk}


def resolve_revert_invoice_status(badge, args):
    """Revert an invoice to the status immediately before its mismatch."""
    from billing.constants import BillStatusChoices
    bill = badge.parent_object
    old_status = bill.status
    bill.status = (
        BillStatusChoices.SENT
        if old_status == BillStatusChoices.PAID
        else BillStatusChoices.DRAFT
    )
    bill.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {
        "action": "reverted_status",
        "old_status": old_status,
        "new_status": bill.status,
    }
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_revert_invoice_status", "bill_id": bill.pk}


def resolve_link_invoice_project(badge, args):
    """Link an invoice to a project."""
    bill = badge.parent_object
    bill.project_id = args["project_id"]
    bill.save(update_fields=["project_id", "updated_at"])
    badge.resolution_data = {"action": "linked_project", "project_id": args["project_id"]}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_link_invoice_project", "bill_id": bill.pk, "project_id": args["project_id"]}


def resolve_archive_invoice(badge, args):
    """Archive an invoice."""
    from billing.constants import BillStatusChoices
    bill = badge.parent_object
    bill.status = BillStatusChoices.CANCELLED
    bill.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "cancelled"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_archive_invoice", "bill_id": bill.pk}


def resolve_mark_invoice_paid(badge, args):
    """Mark an invoice as paid."""
    from billing.constants import BillStatusChoices
    bill = badge.parent_object
    bill.status = BillStatusChoices.PAID
    bill.paid_at = timezone.now()
    bill.save(update_fields=["status", "paid_at", "updated_at"])
    badge.resolution_data = {"action": "marked_paid"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_mark_invoice_paid", "bill_id": bill.pk}


def resolve_write_off(badge, args):
    """Write off an invoice."""
    from billing.constants import BillStatusChoices
    bill = badge.parent_object
    bill.status = BillStatusChoices.CANCELLED
    bill.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "written_off"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_write_off", "bill_id": bill.pk}


# ---------------------------------------------------------------------------
# PO actions
# ---------------------------------------------------------------------------


def resolve_mark_po_received(badge, args):
    """Mark a PO as received (fully delivered)."""
    from purchase_order.constants import OrderStatusChoices
    po = badge.parent_object
    po.status = OrderStatusChoices.DELIVERED
    po.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "marked_received"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_mark_po_received", "po_id": po.pk}


def resolve_cancel_po(badge, args):
    """Cancel a PO."""
    from purchase_order.constants import OrderStatusChoices
    po = badge.parent_object
    po.status = OrderStatusChoices.CANCELED
    po.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "cancelled"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_cancel_po", "po_id": po.pk}


def resolve_close_po(badge, args):
    """Close a received PO by marking it processed."""
    from purchase_order.constants import OrderStatusChoices
    po = badge.parent_object
    po.status = OrderStatusChoices.PROCESSED
    po.save(update_fields=["status", "updated_at"])
    badge.resolution_data = {"action": "closed"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_close_po", "po_id": po.pk}


def resolve_set_po_amount(badge, args):
    """Set the amount on a PO (via line item update). Updates the first item."""
    po = badge.parent_object
    amount = Decimal(str(args["amount"]))
    first_item = po.items.first()
    if first_item is None:
        raise ValueError("Cannot set PO amount because the PO has no line items")
    first_item.unit_cost = amount
    first_item.save(update_fields=["unit_cost", "updated_at"])
    badge.resolution_data = {"action": "set_amount", "amount": str(amount)}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_po_amount", "po_id": po.pk, "amount": str(amount)}


# ---------------------------------------------------------------------------
# Client actions
# ---------------------------------------------------------------------------


def resolve_set_client_email(badge, args):
    """Set client email address."""
    client = badge.parent_object
    client.email = args["email"]
    client.save(update_fields=["email", "updated_at"])
    badge.resolution_data = {"action": "set_email"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_client_email", "client_id": client.pk}


def resolve_set_client_address(badge, args):
    """Set client physical address."""
    client = badge.parent_object
    profile = getattr(client, "client_profile", None)
    if profile:
        profile.address = args["address"]
        profile.save(update_fields=["address", "updated_at"])
    else:
        from client.models import ClientProfile
        profile = ClientProfile.objects.create(user=client, address=args["address"])
    badge.resolution_data = {"action": "set_address"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_set_client_address", "client_id": client.pk}


def resolve_merge_clients(badge, args):
    """Keep the target client, transfer direct client records, archive source."""
    from django.contrib.auth import get_user_model
    from user.constants import UserRoleChoices

    target_id = args["target_id"]
    source_id = args["source_id"]
    if target_id == source_id:
        raise ValueError("Source and target clients must be different")

    User = get_user_model()
    try:
        target = User.objects.get(pk=target_id, role=UserRoleChoices.CLIENT)
        source = User.objects.get(pk=source_id, role=UserRoleChoices.CLIENT)
    except User.DoesNotExist as exc:
        raise ValueError("Source and target must both be client users") from exc

    transferred = {}
    for relation in source._meta.related_objects:
        field = getattr(relation, "field", None)
        if field is None or field.name != "client" or not relation.one_to_many:
            continue
        model = relation.related_model
        count = model._default_manager.filter(**{field.name: source}).update(
            **{field.name: target}
        )
        if count:
            transferred[model._meta.label_lower] = count

    source_profile = getattr(source, "client_profile", None)
    target_profile = getattr(target, "client_profile", None)
    if source_profile and target_profile:
        profile_fields = ("company_name", "phones", "address", "website", "email")
        update_fields = []
        for field_name in profile_fields:
            if not getattr(target_profile, field_name) and getattr(
                source_profile, field_name
            ):
                setattr(target_profile, field_name, getattr(source_profile, field_name))
                update_fields.append(field_name)
        if update_fields:
            target_profile.save(update_fields=[*update_fields, "updated_at"])

    source.is_active = False
    source.save(update_fields=["is_active", "updated_at"])
    badge.resolution_data = {
        "action": "merged",
        "target_id": target_id,
        "source_id": source_id,
        "transferred": transferred,
    }
    badge.save(update_fields=["resolution_data"])
    return {
        "action": "resolve_merge_clients",
        "target_id": target_id,
        "source_id": source_id,
        "transferred": transferred,
    }


def resolve_archive_client(badge, args):
    """Deactivate a client."""
    client = badge.parent_object
    client.is_active = False
    client.save(update_fields=["is_active", "updated_at"])
    badge.resolution_data = {"action": "archived"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_archive_client", "client_id": client.pk}


# ---------------------------------------------------------------------------
# Vendor actions
# ---------------------------------------------------------------------------


def resolve_update_vendor_contact(badge, args):
    """Update vendor contact email and/or phone."""
    vendor = badge.parent_object
    update_fields = []
    if "email" in args and args["email"]:
        vendor.email = args["email"]
        update_fields.append("email")
    if "phone" in args and args["phone"]:
        vendor.phone_number = args["phone"]
        update_fields.append("phone_number")
    if not update_fields:
        raise ValueError("At least one of email or phone is required")
    vendor.save(update_fields=[*update_fields, "updated_at"])
    badge.resolution_data = {"action": "updated_contact"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_update_vendor_contact", "vendor_id": vendor.pk}


def resolve_archive_vendor(badge, args):
    """Deactivate a vendor."""
    vendor = badge.parent_object
    vendor.is_active = False
    vendor.save(update_fields=["is_active", "updated_at"])
    badge.resolution_data = {"action": "archived"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "resolve_archive_vendor", "vendor_id": vendor.pk}


# ---------------------------------------------------------------------------
# Forward to another user
# ---------------------------------------------------------------------------


def forward_to_user(badge, args):
    """Forward this badge to another user. Reassigns owner, keeps badge open."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    new_owner_id = int(args["user_id"])
    try:
        new_owner = User.objects.get(pk=new_owner_id, is_active=True)
    except User.DoesNotExist:
        raise ValueError(f"User {new_owner_id} not found or inactive")

    old_owner_id = badge.owner_id
    badge.owner = new_owner
    badge.routed_to.add(new_owner)
    badge.resolution_data = {"action": "forwarded", "from_user_id": old_owner_id, "to_user_id": new_owner_id}
    badge.save(update_fields=["owner", "resolution_data", "updated_at"])
    return {
        "action": "forward_to_user",
        "badge_id": badge.pk,
        "from_user_id": old_owner_id,
        "to_user_id": new_owner_id,
        "_keep_badge_open": True,
    }


# ---------------------------------------------------------------------------
# Pattern badge handlers
# ---------------------------------------------------------------------------


def pattern_follow_up(badge, args):
    """Bose follows up with the stagnant person directly."""
    badge.resolution_data = {"action": "pattern_follow_up"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "pattern_follow_up"}


def pattern_escalate_to_andy(badge, args):
    """Bose escalates the pattern to Andy."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    andy_email = getattr(
        __import__("django.conf", fromlist=["settings"]).settings,
        "AUDIT_ESCALATION_USER_EMAIL",
        "",
    )
    if not andy_email:
        raise ValueError("AUDIT_ESCALATION_USER_EMAIL not set")
    try:
        andy = User.objects.get(email=andy_email, is_active=True)
    except User.DoesNotExist:
        raise ValueError(f"Andy ({andy_email}) not found or inactive")

    badge.escalate(andy)
    badge.routed_to.add(andy)
    badge.resolution_data = {"action": "pattern_escalated_to_andy"}
    badge.save(update_fields=["resolution_data"])
    return {
        "action": "pattern_escalate_to_andy",
        "escalated_to": andy.email,
        "_keep_badge_open": True,
    }


# ---------------------------------------------------------------------------
# Day 20 escalation decision handlers
# ---------------------------------------------------------------------------


def day20_fix_myself(badge, args):
    """Return the badge to its normal fix options for Bose to resolve."""
    badge.resolution_data = {"action": "bose_fixing_day20"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "day20_fix_myself", "_keep_badge_open": True}


def day20_forward(badge, args):
    """Bose forwards to someone else on Day 20."""
    return forward_to_user(badge, args)


def day20_escalate_andy(badge, args):
    """Bose escalates to Andy on Day 20."""
    from django.contrib.auth import get_user_model
    User = get_user_model()

    andy_email = getattr(
        __import__("django.conf", fromlist=["settings"]).settings,
        "AUDIT_ESCALATION_USER_EMAIL", "",
    )
    if not andy_email:
        raise ValueError("AUDIT_ESCALATION_USER_EMAIL not set")
    try:
        andy = User.objects.get(email=andy_email, is_active=True)
    except User.DoesNotExist:
        raise ValueError(f"Andy ({andy_email}) not found or inactive")

    badge.escalate(andy)
    badge.routed_to.add(andy)
    badge.resolution_data = {"action": "escalated_to_andy_day20"}
    badge.save(update_fields=["resolution_data"])
    return {
        "action": "day20_escalate_andy",
        "badge_id": badge.pk,
        "escalated_to": andy.email,
        "_keep_badge_open": True,
    }


# ---------------------------------------------------------------------------
# Generic reviewed marker (still active / still waiting / I'll follow up)
# ---------------------------------------------------------------------------


def mark_reviewed(badge, args):
    """User acknowledged and will handle — resolves badge but does NOT mark
    as 'data_is_correct' (so anomaly will re-flag on next scan if unfixed)."""
    badge.resolution_data = {"action": "reviewed"}
    badge.save(update_fields=["resolution_data"])
    return {"action": "mark_reviewed"}


# ---------------------------------------------------------------------------
# HANDLERS registry — all accessible via apply_option
# ---------------------------------------------------------------------------


HANDLERS = {
    # Zero time
    "resolve_zero_time_enter": resolve_zero_time_enter,
    "resolve_zero_time_confirm": resolve_zero_time_confirm,
    # Verification
    "verify_data_correct": verify_data_correct,
    "verify_not_duplicate": verify_not_duplicate,
    # Task
    "resolve_mark_complete": resolve_mark_complete,
    "resolve_archive_task": resolve_archive_task,
    "resolve_close_subtasks": resolve_close_subtasks,
    "resolve_reopen_parent": resolve_reopen_parent,
    "resolve_rename_task": resolve_rename_task,
    "resolve_duplicate": resolve_duplicate,
    "resolve_duplicate_keep_other": resolve_duplicate_keep_other,
    "resolve_set_vertical": resolve_set_vertical,
    # Project
    "resolve_set_billing_type": resolve_set_billing_type,
    "resolve_set_project_start_date": resolve_set_project_start_date,
    "resolve_set_project_end_date": resolve_set_project_end_date,
    "resolve_mark_project_completed": resolve_mark_project_completed,
    "resolve_archive_project": resolve_archive_project,
    "resolve_set_work_type": resolve_set_work_type,
    "resolve_reassign_client": resolve_reassign_client,
    # Invoice
    "resolve_set_sent_at_now": resolve_set_sent_at_now,
    "resolve_set_paid_at_now": resolve_set_paid_at_now,
    "resolve_revert_invoice_status": resolve_revert_invoice_status,
    "resolve_link_invoice_project": resolve_link_invoice_project,
    "resolve_archive_invoice": resolve_archive_invoice,
    "resolve_mark_invoice_paid": resolve_mark_invoice_paid,
    "resolve_write_off": resolve_write_off,
    # PO
    "resolve_mark_po_received": resolve_mark_po_received,
    "resolve_cancel_po": resolve_cancel_po,
    "resolve_close_po": resolve_close_po,
    "resolve_set_po_amount": resolve_set_po_amount,
    # Client
    "resolve_set_client_email": resolve_set_client_email,
    "resolve_set_client_address": resolve_set_client_address,
    "resolve_merge_clients": resolve_merge_clients,
    "resolve_archive_client": resolve_archive_client,
    # Vendor
    "resolve_update_vendor_contact": resolve_update_vendor_contact,
    "resolve_archive_vendor": resolve_archive_vendor,
    # Forwarding
    "forward_to_user": forward_to_user,
    # Pattern
    "pattern_follow_up": pattern_follow_up,
    "pattern_escalate_to_andy": pattern_escalate_to_andy,
    # Day 20 escalation
    "day20_fix_myself": day20_fix_myself,
    "day20_forward": day20_forward,
    "day20_escalate_andy": day20_escalate_andy,
    # Generic
    "mark_reviewed": mark_reviewed,
}
