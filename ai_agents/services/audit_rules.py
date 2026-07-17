"""
Audit Scan Rules Engine.

Defines 27 on-demand audit scan rules across 6 domains and provides an
AuditRulesEngine for evaluating them. Audit rules are distinct from
operational badge rules — they use timing="audit" (on-demand + weekly)
rather than real-time/periodic.

Key behaviours:
- `_should_create_badge` pre-create gate for rules that can auto-resolve
  without creating a badge (e.g. single-vertical auto-assignment)
- Deduplication skips previously verified items (resolution_data.action
  in {"data_is_correct", "not_duplicate"})
- Smart routing: ambiguous → Bose, former employee → Bose, unassigned →
  Bose, otherwise → data owner
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Routing helpers
# ---------------------------------------------------------------------------

def _get_triage_user():
    email = getattr(settings, "AUDIT_TRIAGE_USER_EMAIL", "")
    if not email:
        return None
    from django.contrib.auth import get_user_model
    User = get_user_model()
    try:
        return User.objects.get(email=email, is_active=True)
    except User.DoesNotExist:
        logger.warning("AUDIT_TRIAGE_USER_EMAIL=%s not found or inactive", email)
        return None


def _get_user_from_setting(attr: str):
    email = getattr(settings, attr, "")
    if not email:
        return None
    from django.contrib.auth import get_user_model
    User = get_user_model()
    try:
        return User.objects.get(email=email, is_active=True)
    except User.DoesNotExist:
        return None


def _is_former_employee(user):
    """Check if a user appears in the settings-driven former-employee list."""
    if user is None:
        return False
    emails = [e.strip().lower() for e in getattr(settings, "AUDIT_FORMER_EMPLOYEE_EMAILS", [])]
    return (user.email or "").strip().lower() in emails


def _resolve_audit_owner(rule, obj):
    """Smart routing for audit badges (Section 5 of the spec).

    Decision tree:
    1. Ambiguous issue → triage user (Bose)
    2. Data owner is gone (inactive/former employee) → triage user
       - Inactive (is_active == False)
       - Listed in AUDIT_FORMER_EMPLOYEE_EMAILS regardless of is_active
    3. No data owner (unassigned) → triage user
    4. Otherwise → data owner
    """
    triage = _get_triage_user()

    rule_key = rule.get("rule_key", "")
    is_ambiguous = rule.get("ambiguous", False)
    if is_ambiguous and triage:
        return triage

    owner = None
    try:
        owner = _get_data_owner(rule_key, obj)
    except Exception:
        logger.exception("Failed to resolve data owner for %s", rule_key)

    if owner is None:
        return triage
    if not owner.is_active or _is_former_employee(owner):
        return triage

    return owner


def _get_data_owner(rule_key: str, obj):
    """Return the natural data owner for an object."""
    from user.constants import UserRoleChoices

    # Task-based rules → task assignee
    if rule_key in (
        "audit_zero_time_completed",
        "audit_runaway_timer",
        "audit_stale_in_progress",
        "audit_completed_open_subtasks",
        "audit_vague_task_name",
        "audit_timer_overlap",
    ):
        assignee = getattr(obj, "assignee", None)
        if assignee:
            return assignee
        return _get_triage_user()

    # Unassigned vertical → assignee
    if rule_key == "audit_unassigned_vertical":
        assignee = getattr(obj, "assignee", None)
        if assignee:
            return assignee
        return _get_triage_user()

    # Invoice rules → Jacqueline (admin role or explicit setting)
    if rule_key.startswith("audit_invoice"):
        explicit = _get_user_from_setting("AUDIT_INVOICE_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.ADMIN)

    # PO rules → Jana (production_lead or explicit)
    if rule_key.startswith("audit_po"):
        explicit = _get_user_from_setting("AUDIT_PO_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.PRODUCTION_LEAD)

    # Client rules → Michael (owner or explicit)
    if rule_key.startswith("audit_client"):
        explicit = _get_user_from_setting("AUDIT_CLIENT_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.OWNER)

    # Vendor rules → Jana
    if rule_key.startswith("audit_vendor"):
        explicit = _get_user_from_setting("AUDIT_VENDOR_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.PRODUCTION_LEAD)

    # Project rules → project owner or Andy
    if (
        rule_key.startswith("audit_missing_billing_type")
        or rule_key.startswith("audit_project_no_tasks")
        or rule_key.startswith("audit_missing_work_type")
    ):
        explicit = _get_user_from_setting("AUDIT_PROJECT_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.OWNER)

    if rule_key.startswith("audit_missing_dates") or rule_key.startswith("audit_stale_project"):
        created_by = getattr(obj, "created_by", None)
        if created_by and created_by.is_active:
            return created_by
        # First task assignee
        first_task = obj.tasks.select_related("assignee").first()
        if first_task and first_task.assignee and first_task.assignee.is_active:
            return first_task.assignee
        explicit = _get_user_from_setting("AUDIT_PROJECT_USER_EMAIL")
        if explicit:
            return explicit
        return _resolve_by_role(UserRoleChoices.OWNER) or _get_triage_user()

    return _get_triage_user()


def _resolve_by_role(role):
    from django.contrib.auth import get_user_model
    User = get_user_model()
    return User.objects.filter(role=role, is_active=True).first()


def _today():
    return timezone.now().date()


def _days_since(d):
    if d is None:
        return 0
    if hasattr(d, "date"):
        d = d.date()
    return max(0, (_today() - d).days)


# ---------------------------------------------------------------------------
# Task & Time helpers
# ---------------------------------------------------------------------------


def _check_zero_time_completed(task) -> bool:
    from project.constants import TaskStatusChoices
    if task.status != TaskStatusChoices.COMPLETED:
        return False
    elapsed = getattr(task, "timer_elapsed", None)
    if elapsed is None:
        return True
    return elapsed.total_seconds() == 0


def _check_runaway_timer(task) -> bool:
    if not task.timer_started_at:
        return False
    elapsed = timezone.now() - task.timer_started_at
    return elapsed > timedelta(hours=8)


def _check_stale_in_progress(task) -> bool:
    from project.constants import TaskStatusChoices
    if task.status != TaskStatusChoices.IN_PROGRESS:
        return False
    return _days_since(task.updated_at) >= 60


def _check_completed_open_subtasks(task) -> bool:
    from project.constants import TaskStatusChoices
    if task.status != TaskStatusChoices.COMPLETED:
        return False
    return task.subtasks.exclude(
        status__in=[
            TaskStatusChoices.COMPLETED,
            TaskStatusChoices.CANCELLED,
            TaskStatusChoices.ARCHIVED,
        ]
    ).exists()


def _check_duplicate_task(task) -> bool:
    return _duplicate_task_candidate(task) is not None


def _duplicate_task_candidate(task):
    """Return the other task in the canonical duplicate pair, if any."""
    if not task.project_id or not task.assignee_id:
        return None
    from project.models.task import Task

    similar = Task.objects.filter(
        project_id=task.project_id,
        assignee_id=task.assignee_id,
        pk__gt=task.pk,
    ).exclude(
        status="archived",
    )
    task_name_lower = task.name.strip().lower()
    task_start = task.start_at or task.created_at
    task_end = task.due_at or task_start
    for other in similar:
        other_start = other.start_at or other.created_at
        other_end = other.due_at or other_start
        dates_overlap = task_start <= other_end and other_start <= task_end
        if not dates_overlap:
            continue
        other_lower = other.name.strip().lower()
        similarity = _name_similarity(task_name_lower, other_lower)
        if similarity > 0.7:
            return other
    return None


def _name_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    longer = a if len(a) > len(b) else b
    shorter = b if len(a) > len(b) else a
    from difflib import SequenceMatcher
    return SequenceMatcher(None, longer, shorter).ratio()


def _check_vague_task_name(task) -> bool:
    name = (task.name or "").strip()
    if len(name) < 5:
        return True
    generic = {"task", "untitled", "test", "new", "todo", "work", "stuff", "misc"}
    return name.lower() in generic


# ---------------------------------------------------------------------------
# Vertical resolution — derived from assignee role (see project.task_vertical).
# ---------------------------------------------------------------------------


def _vertical_confirmed_for_task(task) -> bool:
    from ai_agents.models import Badge
    from django.contrib.contenttypes.models import ContentType

    ct = ContentType.objects.get_for_model(task)
    return Badge.objects.filter(
        content_type=ct,
        object_id=task.pk,
        rule_key="audit_unassigned_vertical",
        resolved_at__isnull=False,
        resolution_data__action="set_vertical",
    ).exists()


def _check_unassigned_vertical(task) -> bool:
    """Task vertical is ambiguous under TaskFilterSet vertical classification."""
    from project.task_vertical import task_has_unassigned_vertical

    return task_has_unassigned_vertical(
        task,
        vertical_confirmed=_vertical_confirmed_for_task(task),
    )




def _check_timer_overlap(task) -> bool:
    return False  # handled as a cross-task aggregate check in the scan loop


# ---------------------------------------------------------------------------
# Project helpers
# ---------------------------------------------------------------------------


def _check_missing_billing_type(project) -> bool:
    if project.status in ("completed", "cancelled", "archived"):
        return False
    return not getattr(project, "billing_type", None)


def _check_missing_dates(project) -> bool:
    if project.status in ("completed", "cancelled", "archived"):
        return False
    return project.start_date is None or project.est_end_date is None


def _check_stale_project(project) -> bool:
    if project.status in ("completed", "cancelled", "archived"):
        return False
    return _days_since(project.updated_at) >= 60


def _check_project_no_tasks(project) -> bool:
    return not project.tasks.exists()


def _check_missing_work_type(project) -> bool:
    if project.status in ("completed", "cancelled", "archived"):
        return False
    return getattr(project, "work_type_id", None) is None


def _check_wrong_client(project) -> bool:
    if not project.client:
        return False
    client_name = (project.client.name or "").lower()
    project_name = (project.name or "").lower()
    known_keys = {"hb", "msb", "mshb", "desert sky"}
    for key in known_keys:
        if key in project_name:
            if key not in client_name:
                return True
    return False


# ---------------------------------------------------------------------------
# Invoice helpers
# ---------------------------------------------------------------------------


def _check_invoice_status_mismatch(bill) -> bool:
    from billing.constants import BillStatusChoices
    if bill.status == BillStatusChoices.SENT and bill.sent_at is None:
        return True
    if bill.status == BillStatusChoices.PAID and bill.paid_at is None:
        return True
    return False


def _check_invoice_no_project(bill) -> bool:
    return bill.project_id is None


def _check_invoice_stale_unpaid(bill) -> bool:
    from billing.constants import BillStatusChoices
    if bill.status != BillStatusChoices.SENT:
        return False
    if bill.sent_at is None:
        return False
    return _days_since(bill.sent_at) >= 45


def _check_orphan_invoice(bill) -> bool:
    total = getattr(bill, "total_amount", None)
    has_line_items = False
    for accessor in (
        "product_lines", "task_lines", "vendor_service_lines",
        "additional_fee_lines", "po_lines", "co_lines", "shipment_lines",
        "project_task_lines",
    ):
        rel = getattr(bill, accessor, None)
        if rel is not None:
            try:
                if rel.filter(is_active=True).exists():
                    has_line_items = True
                    break
            except Exception:
                logger.exception("Failed to check %s on bill pk=%s", accessor, getattr(bill, "pk", None))
    return not total or not has_line_items


# ---------------------------------------------------------------------------
# PO helpers
# ---------------------------------------------------------------------------


def _check_po_stale_pending(po) -> bool:
    from purchase_order.constants import OrderStatusChoices
    if po.status not in (OrderStatusChoices.PENDING, "placed"):
        return False
    return _days_since(po.updated_at) >= 60


def _check_po_received_not_closed(po) -> bool:
    from purchase_order.constants import OrderStatusChoices
    return po.status == OrderStatusChoices.DELIVERED


def _check_po_amount_zero(po) -> bool:
    total = getattr(po, "total", None)
    if total is None:
        from decimal import Decimal
        total = sum(
            ((li.unit_cost or Decimal("0")) * (li.quantity or 0))
            for li in po.items.all()
        )
    return total == 0


# ---------------------------------------------------------------------------
# Client helpers
# ---------------------------------------------------------------------------


def _check_client_missing_email(client_user) -> bool:
    email = getattr(client_user, "email", "")
    return not email or not email.strip()


def _check_client_missing_address(client_user) -> bool:
    profile = getattr(client_user, "client_profile", None)
    if profile is None:
        return True
    address = getattr(profile, "address", "")
    return not address or not address.strip()


def _check_client_duplicate(client_user) -> bool:
    from django.contrib.auth import get_user_model
    from user.constants import UserRoleChoices
    User = get_user_model()
    name = (client_user.name or "").strip().lower()
    if not name:
        return False
    similar = User.objects.filter(
        role=UserRoleChoices.CLIENT,
    ).exclude(pk=client_user.pk).values_list("name", "id")
    for other_name, other_id in similar:
        other_lower = (other_name or "").strip().lower()
        if _name_similarity(name, other_lower) > 0.7:
            return True
    return False


def _check_client_no_projects(client_user) -> bool:
    from project.models.project import Project
    return not Project.objects.filter(client=client_user).exists()


# ---------------------------------------------------------------------------
# Vendor helpers
# ---------------------------------------------------------------------------


def _check_vendor_no_contact(vendor) -> bool:
    email = getattr(vendor, "email", "")
    phone = getattr(vendor, "phone_number", "")
    return (not email or not email.strip()) and (not phone or not phone.strip())


def _check_vendor_no_activity(vendor) -> bool:
    from purchase_order.models.order import Order
    cutoff = _today() - timedelta(days=180)
    return not Order.objects.filter(vendor=vendor, order_date__gte=cutoff).exists()


# ---------------------------------------------------------------------------
# DOMAIN_SCAN_CONFIG — maps domain keys to the querysets and rules to evaluate
# ---------------------------------------------------------------------------

# Each entry: {"label": str, "querysets": list of (name, queryset), "rules": list of rule dicts}
# Rules in this file use timing="audit" so they NEVER fire from post_save signals
# or the periodic sweep — they only run via on-demand or weekly audit scans.

def _resolve_domain_configs():
    from purchase_order.models import Vendor
    from purchase_order.models.order import Order as PO

    DOMAIN_SCAN_CONFIG = {
        "tasks_and_time": {
            "label": "Tasks & Time",
            "querysets": [
                ("all_tasks", lambda: __import__("project.models.task", fromlist=["Task"]).Task.objects.all()),
            ],
            "rules": [
                {
                    "rule_key": "audit_zero_time_completed",
                    "badge_type": "warning",
                    "description": "Task completed with 0:00 tracked time",
                    "check": _check_zero_time_completed,
                    "ambiguous": False,
                    "options": [
                        {"key": "enter_time", "label": "Enter actual time spent", "handler": "resolve_zero_time_enter", "args_schema": [{"name": "time_input", "type": "string", "required": True, "label": "Time (e.g. 1:30, 1.5h, 90m)"}]},
                        {"key": "confirm_zero", "label": "This task didn't require tracked time — confirm 0:00", "handler": "resolve_zero_time_confirm", "args_schema": []},
                        {"key": "forward_to_user", "label": "Forward to someone who knows", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_runaway_timer",
                    "badge_type": "warning",
                    "description": "Task with >8 continuous hours in a single timer session",
                    "check": _check_runaway_timer,
                    "ambiguous": False,
                    "options": [
                        {"key": "data_correct", "label": "Yes, I worked that long — data is correct", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "enter_time", "label": "Timer ran over — actual was about", "handler": "resolve_zero_time_enter", "args_schema": [{"name": "time_input", "type": "string", "required": True, "label": "Time"}]},
                        {"key": "forward_to_user", "label": "Forward to someone who knows", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_stale_in_progress",
                    "badge_type": "info",
                    "description": "Task in progress with no update in 60+ days",
                    "check": _check_stale_in_progress,
                    "ambiguous": False,
                    "options": [
                        {"key": "still_working", "label": "Still working on it — I'll update it", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "mark_complete", "label": "It's done — mark complete", "handler": "resolve_mark_complete", "args_schema": []},
                        {"key": "archive_it", "label": "No longer needed — archive it", "handler": "resolve_archive_task", "args_schema": []},
                        {"key": "forward_to_user", "label": "Forward to someone who knows", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_completed_open_subtasks",
                    "badge_type": "warning",
                    "description": "Parent task completed but subtasks still open",
                    "check": _check_completed_open_subtasks,
                    "ambiguous": False,
                    "options": [
                        {"key": "close_subtasks", "label": "Subtasks are done too — close them all", "handler": "resolve_close_subtasks", "args_schema": []},
                        {"key": "reopen_parent", "label": "Parent shouldn't be complete — reopen it", "handler": "resolve_reopen_parent", "args_schema": []},
                        {"key": "leave_as_is", "label": "Subtasks are independent — leave as-is", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "forward_to_user", "label": "Forward to someone who knows", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_duplicate_task",
                    "badge_type": "warning",
                    "description": "Two tasks in the same project with similar names",
                    "check": _check_duplicate_task,
                    "ambiguous": True,
                    "options": [
                        {"key": "keep_a", "label": "They're duplicates — keep this task", "handler": "resolve_duplicate", "args_schema": []},
                        {"key": "keep_b", "label": "They're duplicates — keep the other task", "handler": "resolve_duplicate_keep_other", "args_schema": []},
                        {"key": "not_duplicates", "label": "Not duplicates — different work", "handler": "verify_not_duplicate", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_vague_task_name",
                    "badge_type": "info",
                    "description": "Task name is too short or too generic",
                    "check": _check_vague_task_name,
                    "ambiguous": True,
                    "options": [
                        {"key": "rename_to", "label": "Rename to", "handler": "resolve_rename_task", "args_schema": [{"name": "new_name", "type": "string", "required": True, "label": "New task name"}]},
                        {"key": "forward_to_assignee", "label": "Forward to assignee for naming", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_unassigned_vertical",
                    "badge_type": "warning",
                    "description": "Task has vertical set to 'unassigned'",
                    "check": _check_unassigned_vertical,
                    "ambiguous": False,
                    "pre_create": "audit_unassigned_vertical",  # triggers _should_create_badge
                    "options": [
                        {"key": "set_vertical", "label": "Select vertical", "handler": "resolve_set_vertical", "args_schema": [{"name": "vertical", "type": "string", "required": True, "label": "Vertical"}]},
                        {"key": "forward_to_user", "label": "Forward to someone who knows", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_timer_overlap",
                    "badge_type": "warning",
                    "description": "More than 10 hours tracked in a single calendar day",
                    "check": _check_timer_overlap,
                    "ambiguous": True,
                    "options": [
                        {"key": "forward_to_user", "label": "Forward to person for review", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
            ],
        },
        "projects": {
            "label": "Projects",
            "querysets": [
                ("active_projects", lambda: __import__("project.models.project", fromlist=["Project"]).Project.objects.all()),
            ],
            "rules": [
                {
                    "rule_key": "audit_missing_billing_type",
                    "badge_type": "warning",
                    "description": "Active project with billing_type not set",
                    "check": _check_missing_billing_type,
                    "ambiguous": False,
                    "options": [
                        {"key": "set_retainer", "label": "Retainer", "handler": "resolve_set_billing_type", "args_schema": [{"name": "billing_type", "type": "string", "required": True, "label": "Billing type", "default": "retainer"}]},
                        {"key": "set_hourly", "label": "Hourly", "handler": "resolve_set_billing_type", "args_schema": [{"name": "billing_type", "type": "string", "required": True, "label": "Billing type", "default": "hourly"}]},
                        {"key": "set_project_based", "label": "Project-based", "handler": "resolve_set_billing_type", "args_schema": [{"name": "billing_type", "type": "string", "required": True, "label": "Billing type", "default": "project_based"}]},
                        {"key": "set_out_of_scope", "label": "Out of scope", "handler": "resolve_set_billing_type", "args_schema": [{"name": "billing_type", "type": "string", "required": True, "label": "Billing type", "default": "out_of_scope"}]},
                    ],
                },
                {
                    "rule_key": "audit_missing_dates",
                    "badge_type": "warning",
                    "description": "Active project missing start_date or est_end_date",
                    "check": _check_missing_dates,
                    "ambiguous": False,
                    "options": [
                        {"key": "set_start_date", "label": "Set start date", "handler": "resolve_set_project_start_date", "args_schema": [{"name": "date", "type": "date", "required": True, "label": "Start date"}]},
                        {"key": "set_end_date", "label": "Set estimated end date", "handler": "resolve_set_project_end_date", "args_schema": [{"name": "date", "type": "date", "required": True, "label": "End date"}]},
                        {"key": "forward_to_user", "label": "Forward to project owner", "handler": "forward_to_user", "args_schema": [{"name": "user_id", "type": "integer", "required": True, "label": "User ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_stale_project",
                    "badge_type": "warning",
                    "description": "Active project with no updates in 60+ days",
                    "check": _check_stale_project,
                    "ambiguous": False,
                    "options": [
                        {"key": "still_active", "label": "Still active — I'll update it", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "mark_completed", "label": "It's done — mark completed", "handler": "resolve_mark_project_completed", "args_schema": []},
                        {"key": "archive_it", "label": "Archive it", "handler": "resolve_archive_project", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_project_no_tasks",
                    "badge_type": "warning",
                    "description": "Project exists but has zero tasks",
                    "check": _check_project_no_tasks,
                    "ambiguous": False,
                    "options": [
                        {"key": "needs_tasks", "label": "Tasks need to be created", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "placeholder", "label": "It's a placeholder — leave it", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "archive_it", "label": "Archive — it was a mistake", "handler": "resolve_archive_project", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_missing_work_type",
                    "badge_type": "warning",
                    "description": "Active project with work_type not set",
                    "check": _check_missing_work_type,
                    "ambiguous": False,
                    "options": [
                        {"key": "set_work_type", "label": "Set work type", "handler": "resolve_set_work_type", "args_schema": [{"name": "work_type_id", "type": "integer", "required": True, "label": "Work type ID"}]},
                    ],
                },
                {
                    "rule_key": "audit_wrong_client",
                    "badge_type": "warning",
                    "description": "Project name may reference a different client",
                    "check": _check_wrong_client,
                    "ambiguous": True,
                    "options": [
                        {"key": "client_correct", "label": "Client is correct — name is misleading", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "reassign_client", "label": "Reassign to correct client", "handler": "resolve_reassign_client", "args_schema": [{"name": "client_id", "type": "integer", "required": True, "label": "Client user ID"}]},
                    ],
                },
            ],
        },
        "invoices_and_billing": {
            "label": "Invoices & Billing",
            "querysets": [
                ("all_bills", lambda: __import__("billing.models", fromlist=["Bill"]).Bill.objects.all()),
            ],
            "rules": [
                {
                    "rule_key": "audit_invoice_status_mismatch",
                    "badge_type": "warning",
                    "description": "Invoice status and timestamps don't match",
                    "check": _check_invoice_status_mismatch,
                    "ambiguous": False,
                    "options": [
                        {"key": "set_sent_date", "label": "It was sent — I'll set the date", "handler": "resolve_set_sent_at_now", "args_schema": []},
                        {"key": "set_paid_date", "label": "It was paid — I'll set the date", "handler": "resolve_set_paid_at_now", "args_schema": []},
                        {"key": "revert_status", "label": "Status is wrong — revert", "handler": "resolve_revert_invoice_status", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_invoice_no_project",
                    "badge_type": "warning",
                    "description": "Invoice not linked to any project",
                    "check": _check_invoice_no_project,
                    "ambiguous": False,
                    "options": [
                        {"key": "link_project", "label": "Link to project", "handler": "resolve_link_invoice_project", "args_schema": [{"name": "project_id", "type": "integer", "required": True, "label": "Project ID"}]},
                        {"key": "standalone", "label": "It's standalone — that's correct", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "delete_it", "label": "It was a mistake — archive", "handler": "resolve_archive_invoice", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_invoice_stale_unpaid",
                    "badge_type": "warning",
                    "description": "Invoice sent 45+ days ago, still unpaid",
                    "check": _check_invoice_stale_unpaid,
                    "ambiguous": False,
                    "options": [
                        {"key": "mark_paid", "label": "Payment received — mark paid", "handler": "resolve_mark_invoice_paid", "args_schema": []},
                        {"key": "follow_up", "label": "Still outstanding — I'll follow up", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "write_off", "label": "Write off — won't be collected", "handler": "resolve_write_off", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_orphan_invoice",
                    "badge_type": "warning",
                    "description": "Invoice with $0 amount or no line items",
                    "check": _check_orphan_invoice,
                    "ambiguous": False,
                    "options": [
                        {"key": "delete_draft", "label": "It was a draft — delete it", "handler": "resolve_archive_invoice", "args_schema": []},
                        {"key": "needs_lines", "label": "It needs line items — I'll fix it", "handler": "mark_reviewed", "args_schema": []},
                    ],
                },
            ],
        },
        "orders_and_pos": {
            "label": "Orders & POs",
            "querysets": [
                ("all_pos", lambda: PO.objects.all()),
            ],
            "rules": [
                {
                    "rule_key": "audit_po_stale_pending",
                    "badge_type": "warning",
                    "description": "PO pending or ordered for 60+ days with no update",
                    "check": _check_po_stale_pending,
                    "ambiguous": False,
                    "options": [
                        {"key": "still_waiting", "label": "Still waiting on vendor", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "mark_received", "label": "Vendor delivered — update to received", "handler": "resolve_mark_po_received", "args_schema": []},
                        {"key": "cancel_po", "label": "Cancel this PO", "handler": "resolve_cancel_po", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_po_received_not_closed",
                    "badge_type": "warning",
                    "description": "PO fully received but not closed/completed",
                    "check": _check_po_received_not_closed,
                    "ambiguous": False,
                    "options": [
                        {"key": "close_po", "label": "Everything's accounted for — close it", "handler": "resolve_close_po", "args_schema": []},
                        {"key": "leave_open", "label": "Still has outstanding items — leave open", "handler": "verify_data_correct", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_po_amount_zero",
                    "badge_type": "warning",
                    "description": "PO has $0 total amount",
                    "check": _check_po_amount_zero,
                    "ambiguous": False,
                    "options": [
                        {"key": "enter_amount", "label": "Enter correct amount", "handler": "resolve_set_po_amount", "args_schema": [{"name": "amount", "type": "decimal", "required": True, "label": "Amount"}]},
                        {"key": "confirm_zero", "label": "It was a sample/no-cost order — confirm $0", "handler": "verify_data_correct", "args_schema": []},
                    ],
                },
            ],
        },
        "clients": {
            "label": "Clients",
            "querysets": [
                ("all_clients", lambda: __import__("django.contrib.auth", fromlist=["get_user_model"]).get_user_model().objects.filter(
                    role=__import__("user.constants", fromlist=["UserRoleChoices"]).UserRoleChoices.CLIENT,
                )),
            ],
            "rules": [
                {
                    "rule_key": "audit_client_missing_email",
                    "badge_type": "warning",
                    "description": "Client has no email address",
                    "check": _check_client_missing_email,
                    "ambiguous": False,
                    "options": [
                        {"key": "enter_email", "label": "Enter email", "handler": "resolve_set_client_email", "args_schema": [{"name": "email", "type": "string", "required": True, "label": "Email"}]},
                        {"key": "not_needed", "label": "Client doesn't need email on file — confirm", "handler": "verify_data_correct", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_client_missing_address",
                    "badge_type": "warning",
                    "description": "Client has no physical address on file",
                    "check": _check_client_missing_address,
                    "ambiguous": False,
                    "options": [
                        {"key": "enter_address", "label": "Enter address", "handler": "resolve_set_client_address", "args_schema": [{"name": "address", "type": "string", "required": True, "label": "Address"}]},
                        {"key": "digital_only", "label": "Not needed — digital-only client", "handler": "verify_data_correct", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_client_duplicate",
                    "badge_type": "warning",
                    "description": "Two client profiles with very similar names",
                    "check": _check_client_duplicate,
                    "ambiguous": True,
                    "options": [
                        {"key": "merge_into_a", "label": "They're the same — merge", "handler": "resolve_merge_clients", "args_schema": [{"name": "target_id", "type": "integer", "required": True, "label": "Keep this client ID"}, {"name": "source_id", "type": "integer", "required": True, "label": "Merge this client ID"}]},
                        {"key": "not_duplicates", "label": "Different clients — not a duplicate", "handler": "verify_not_duplicate", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_client_no_projects",
                    "badge_type": "warning",
                    "description": "Client has no active projects",
                    "check": _check_client_no_projects,
                    "ambiguous": False,
                    "options": [
                        {"key": "needs_projects", "label": "Client is active — projects need to be created", "handler": "mark_reviewed", "args_schema": []},
                        {"key": "archive_client", "label": "Client is inactive — archive", "handler": "resolve_archive_client", "args_schema": []},
                        {"key": "prospect", "label": "It's a prospect — leave for now", "handler": "verify_data_correct", "args_schema": []},
                    ],
                },
            ],
        },
        "vendors": {
            "label": "Vendors",
            "querysets": [
                ("all_vendors", lambda: Vendor.objects.all()),
            ],
            "rules": [
                {
                    "rule_key": "audit_vendor_no_contact",
                    "badge_type": "warning",
                    "description": "Vendor has no contact email or phone",
                    "check": _check_vendor_no_contact,
                    "ambiguous": False,
                    "options": [
                        {"key": "update_contact", "label": "Update contact: enter email + phone", "handler": "resolve_update_vendor_contact", "args_schema": [{"name": "email", "type": "string", "required": False, "label": "Email"}, {"name": "phone", "type": "string", "required": False, "label": "Phone"}]},
                        {"key": "archive_vendor", "label": "We don't work with them anymore — archive", "handler": "resolve_archive_vendor", "args_schema": []},
                    ],
                },
                {
                    "rule_key": "audit_vendor_no_activity",
                    "badge_type": "info",
                    "description": "Vendor with no POs in 6+ months",
                    "check": _check_vendor_no_activity,
                    "ambiguous": False,
                    "options": [
                        {"key": "keep_vendor", "label": "Still an active vendor — keep", "handler": "verify_data_correct", "args_schema": []},
                        {"key": "archive_vendor", "label": "No longer using — archive", "handler": "resolve_archive_vendor", "args_schema": []},
                    ],
                },
            ],
        },
    }
    return DOMAIN_SCAN_CONFIG


# ---------------------------------------------------------------------------
# AuditRulesEngine
# ---------------------------------------------------------------------------


class AuditRulesEngine:
    """Evaluates audit badge rules against domain objects and creates/resolves badges."""

    def run_domain_scan(self, domain, incremental=False, scan_record_id=None):
        configs = _resolve_domain_configs()
        config = configs.get(domain)
        if config is None:
            raise ValueError(f"Unknown audit domain: {domain}")

        from ai_agents.models import AuditScanRecord

        if scan_record_id is not None:
            record = AuditScanRecord.objects.get(pk=scan_record_id)
            record.status = "running"
            record.started_at = timezone.now()
            record.save(update_fields=["status", "started_at"])
        else:
            record = AuditScanRecord.objects.create(
                domain=domain,
                status="running",
                started_at=timezone.now(),
                is_initial=not incremental,
            )

        total_created = 0
        total_skipped = 0
        total_evaluated = 0
        total_objects_all = 0

        try:
            for qs_name, qs_factory in config["querysets"]:
                qs = qs_factory()
                if incremental:
                    last_scan = AuditScanRecord.objects.filter(
                        domain=domain, status="completed",
                    ).order_by("-completed_at").first()
                    if last_scan and last_scan.completed_at:
                        qs = qs.filter(updated_at__gte=last_scan.completed_at)

                total_objects = qs.count()
                total_objects_all += total_objects
                record.total_objects_evaluated = total_objects_all
                record.save(update_fields=["total_objects_evaluated"])

                for idx, obj in enumerate(qs.iterator()):
                    try:
                        created, skipped = self._evaluate_object(obj, config["rules"])
                    except Exception:
                        logger.exception(
                            "Audit rule failed for %s pk=%s", domain, getattr(obj, "pk", None),
                        )
                        created, skipped = 0, 0

                    total_created += created
                    total_skipped += skipped
                    total_evaluated += 1

                    if total_evaluated % 50 == 0:
                        record.current_progress = total_evaluated
                        record.badges_created = total_created
                        record.badges_skipped = total_skipped
                        record.save(update_fields=["current_progress", "badges_created", "badges_skipped"])

            record.status = "completed"
            record.completed_at = timezone.now()
            record.current_progress = total_objects_all
            record.badges_created = total_created
            record.badges_skipped = total_skipped
            record.save()

        except Exception as exc:
            record.status = "failed"
            record.error_message = str(exc)
            record.completed_at = timezone.now()
            record.save()
            raise

        return {
            "domain": domain,
            "status": "completed",
            "evaluated": total_evaluated,
            "created": total_created,
            "skipped": total_skipped,
            "scan_id": record.pk,
        }

    def run_all_domains(self, incremental=False):
        configs = _resolve_domain_configs()
        results = {}
        for domain in configs.keys():
            try:
                result = self.run_domain_scan(domain, incremental=incremental)
                results[domain] = result
            except Exception as exc:
                logger.exception("Domain scan failed: %s", domain)
                results[domain] = {"domain": domain, "status": "failed", "error": str(exc)}
        return results

    def _evaluate_object(self, obj, rules):
        from django.contrib.contenttypes.models import ContentType

        created = 0
        skipped = 0

        ct = ContentType.objects.get_for_model(obj)
        for rule in rules:
            rule_key = rule["rule_key"]

            try:
                condition_failed = rule["check"](obj)
            except Exception:
                logger.exception("Rule check raised for %s", rule_key)
                continue

            if not condition_failed:
                continue

            # Pre-create gate — some rules auto-resolve without a badge
            if not self._should_create_badge(rule, obj):
                skipped += 1
                continue

            # Deduplication: skip if already has open badge
            if self._has_open_badge(ct, obj.pk, rule_key):
                skipped += 1
                continue

            # Deduplication: skip if previously verified
            if self._was_verified(ct, obj, rule_key):
                skipped += 1
                continue

            # Check if anomaly returned — badge was resolved but the fix didn't
            # stick. Only skip when the resolution was a true verification
            # (data_is_correct / not_duplicate), which _was_verified already
            # caught.  Otherwise let the badge be re-created so the issue
            # resurfaces.
            if self._should_skip_returned_anomaly(ct, obj.pk, rule_key):
                skipped += 1
                continue

            # Smart routing
            owner = _resolve_audit_owner(rule, obj)
            if owner is None:
                logger.warning("No routable user for rule %s on %s pk=%s", rule_key, ct.model, obj.pk)
                skipped += 1
                continue

            try:
                with transaction.atomic():
                    if not self._has_open_badge(ct, obj.pk, rule_key):
                        badge = self._create_badge(rule, ct, obj, owner)
                        if badge:
                            created += 1
            except IntegrityError:
                # A concurrent scan created the same open badge after our
                # pre-check. The database uniqueness constraint is the final
                # idempotency guard, so this attempt is a normal skip.
                skipped += 1
            except Exception:
                logger.exception("Failed to create badge for %s", rule_key)

        return created, skipped

    def _should_create_badge(self, rule, obj) -> bool:
        """Pre-create gate. Returns False if the condition should be auto-resolved
        without creating a badge."""
        return True

    def _has_open_badge(self, ct, object_id, rule_key):
        from ai_agents.models import Badge
        return Badge.objects.filter(
            content_type=ct,
            object_id=object_id,
            rule_key=rule_key,
            resolved_at__isnull=True,
        ).exists()

    def _was_verified(self, ct, obj, rule_key):
        """Check if a previously resolved badge was verified as not-an-issue."""
        from ai_agents.models import Badge

        object_id = obj.pk if hasattr(obj, "pk") else obj
        verified = Badge.objects.filter(
            content_type=ct,
            object_id=object_id,
            rule_key=rule_key,
            resolved_at__isnull=False,
            resolution_data__action__in=["data_is_correct", "not_duplicate"],
        )
        if rule_key == "audit_duplicate_task":
            if not hasattr(obj, "pk"):
                try:
                    obj = ct.model_class().objects.get(pk=object_id)
                except ct.model_class().DoesNotExist:
                    return False
            other = _duplicate_task_candidate(obj)
            if other is None:
                return False
            verified = verified.filter(
                resolution_data__pair_ids=sorted([obj.pk, other.pk])
            )
        return verified.exists()

    def _should_skip_returned_anomaly(self, ct, object_id, rule_key):
        """Check whether badge re-creation should be suppressed for a
        returned anomaly.

        Finds the most recently resolved badge for this rule_key+object.
        - If the resolution action was "data_is_correct" or "not_duplicate",
          skip (the user confirmed the data is fine; already handled by
          _was_verified but this double-checks).
        - If the resolution action was anything else (e.g. "reviewed",
          "set_vertical", "marked_complete" etc.) and the check condition
          is still true, allow badge re-creation (do NOT skip).
        - If no resolved badge exists, this is a first-time creation
          (do NOT skip).

        Returns True to skip, False to allow badge creation.
        """
        from ai_agents.models import Badge

        last_resolved = Badge.objects.filter(
            content_type=ct,
            object_id=object_id,
            rule_key=rule_key,
            resolved_at__isnull=False,
        ).order_by("-resolved_at").first()

        if last_resolved is None:
            return False  # first time, don't skip

        action = (last_resolved.resolution_data or {}).get("action", "")
        if rule_key == "audit_duplicate_task":
            # Pair-specific verification is handled by _was_verified.
            return False
        if action in ("data_is_correct", "not_duplicate"):
            return True  # user confirmed it's fine, don't re-flag

        # Action was something other than a verification, and the check
        # condition is still true — anomaly returned, recreate the badge.
        return False

    def _create_badge(self, rule, ct, obj, owner):
        from ai_agents.models import Badge

        desc = rule.get("description", "")
        if callable(desc):
            desc = desc(obj)

        badge = Badge(
            badge_type=rule.get("badge_type", "warning"),
            content_type=ct,
            object_id=obj.pk,
            description=desc,
            rule_key=rule["rule_key"],
            owner=owner,
        )
        if rule["rule_key"] == "audit_duplicate_task":
            other = _duplicate_task_candidate(obj)
            if other is None:
                return None
            badge.resolution_data = {
                "duplicate_task_id": other.pk,
                "pair_ids": sorted([obj.pk, other.pk]),
            }
        badge.save()
        badge.routed_to.set([owner])
        logger.info(
            "Audit badge created: [%s] %s on %s pk=%s → %s",
            badge.badge_type, rule["rule_key"], ct.model, obj.pk, owner.email,
        )
        return badge


# ---------------------------------------------------------------------------
# Timer overlap — aggregate cross-task rule
# ---------------------------------------------------------------------------


def detect_timer_overlaps():
    """Cross-task check: same person with >10 hours total tracked in a calendar day.

    Returns a list of (owner_user, date, total_hours_str, task_summary_list) tuples.
    Called from the scan task after individual rules are evaluated.
    """
    from django.contrib.auth import get_user_model
    from project.models.task import TimeTracker
    from django.db.models import Sum

    User = get_user_model()
    results = []

    over_limit_days = TimeTracker.objects.values("user_id", "date").annotate(
        total_elapsed=Sum("total_duration"),
    ).filter(total_elapsed__gt=timedelta(hours=10))

    for row in over_limit_days:
        user_id = row["user_id"]
        if user_id is None:
            continue
        try:
            owner = User.objects.get(pk=user_id, is_active=True)
        except User.DoesNotExist:
            continue

        triage = _get_triage_user()
        if triage is None:
            continue

        trackers = list(
            TimeTracker.objects.filter(user_id=user_id, date=row["date"])
            .select_related("task")
            .order_by("-total_duration")[:20]
        )
        if not trackers:
            continue

        task_summary = [
            {
                "id": tracker.task_id,
                "name": tracker.task.name,
                "hours": round(tracker.total_duration.total_seconds() / 3600, 2),
            }
            for tracker in trackers
        ]
        total_hours = round(row["total_elapsed"].total_seconds() / 3600, 2)

        try:
            from django.contrib.contenttypes.models import ContentType
            tracker_ct = ContentType.objects.get_for_model(TimeTracker)
            representative = trackers[0]
            from ai_agents.models import Badge

            if not Badge.objects.filter(
                content_type=tracker_ct,
                object_id=representative.pk,
                rule_key="audit_timer_overlap",
                resolved_at__isnull=True,
            ).exists():
                badge = Badge(
                    badge_type="warning",
                    content_type=tracker_ct,
                    object_id=representative.pk,
                    description=(
                        f"{owner.name} has {total_hours}h tracked on {row['date']}. "
                        "The daily total exceeds 10 hours."
                    ),
                    rule_key="audit_timer_overlap",
                    owner=triage,
                    resolution_data={
                        "user_id": owner.pk,
                        "date": row["date"].isoformat(),
                        "total_hours": total_hours,
                        "tasks": task_summary,
                    },
                )
                badge.save()
                badge.routed_to.set([triage])
                results.append(
                    {
                        "owner": owner.email,
                        "date": row["date"].isoformat(),
                        "total_hours": total_hours,
                        "tasks": task_summary,
                    }
                )
        except Exception:
            logger.exception("Failed to create timer_overlap badge for user %s", owner.email)

    return results


# ---------------------------------------------------------------------------
# Helper: get all rules for a domain
# ---------------------------------------------------------------------------


def get_domain_rules(domain):
    configs = _resolve_domain_configs()
    config = configs.get(domain, {})
    return config.get("rules", [])


def get_all_domains():
    return list(_resolve_domain_configs().keys())


def get_domain_label(domain):
    configs = _resolve_domain_configs()
    config = configs.get(domain, {})
    return config.get("label", domain)


def get_audit_options_for_rule(rule_key: str, badge=None):
    """Return the options list for a given audit rule_key, or empty list.

    Searches all domains in DOMAIN_SCAN_CONFIG for the matching rule key.
    Returns options formatted as (key, label, args_schema) matching the
    operational badge_rules.get_options_for_rule format.

    When badge is provided and rule_key is "audit_unassigned_vertical", the
    static free-text "set_vertical" option is replaced with dynamically
    generated chip options — one per key in the assignee's vertical_map —
    so the frontend can show confirmation chips instead of a text field.
    """
    configs = _resolve_domain_configs()
    for config in configs.values():
        for rule in config.get("rules", []):
            if rule.get("rule_key") == rule_key:
                options = rule.get("options", [])
                if rule_key == "audit_unassigned_vertical" and badge is not None:
                    options = _expand_vertical_chip_options(badge, options)
                elif rule_key == "audit_invoice_status_mismatch" and badge is not None:
                    from billing.constants import BillStatusChoices

                    status = getattr(badge.parent_object, "status", None)
                    relevant_key = (
                        "set_paid_date"
                        if status == BillStatusChoices.PAID
                        else "set_sent_date"
                    )
                    options = [
                        option
                        for option in options
                        if option["key"] in (relevant_key, "revert_status")
                    ]
                return options
    return []


def _expand_vertical_chip_options(badge, base_options):
    """Replace the static set_vertical option with one chip per vertical.

    When the task assignee's role maps to zero verticals (admin, owner,
    'other', project manager, or no assignee), show all available verticals
    as chips.  When the assignee's role maps to multiple verticals, show only
    the matching vertical chips.

    Keeps the forward_to_user option alongside chips.
    """
    from project.task_vertical import get_task_vertical_keys, vertical_role_map

    parent_obj = getattr(badge, "parent_object", None)
    if parent_obj is None:
        return base_options

    keys = get_task_vertical_keys(parent_obj)
    if keys in (frozenset({"unassigned"}), frozenset({"other"})):
        verticals = set(vertical_role_map().keys())
    else:
        verticals = set(keys)

    chips = []
    for vert_key in sorted(verticals):
        chips.append({
            "key": "set_vertical",
            "label": f"Set to {vert_key}",
            "handler": "resolve_set_vertical",
            "args_schema": [
                {"name": "vertical", "type": "string", "required": True,
                 "label": "Vertical", "default": vert_key, "hidden": True},
            ],
        })

    # Keep forward_to_user (and any non-set_vertical options)
    for opt in base_options:
        if opt.get("key") not in ("set_vertical", "forward_to_user"):
            chips.append(opt)
        elif opt.get("key") == "forward_to_user":
            chips.append(opt)

    return chips
