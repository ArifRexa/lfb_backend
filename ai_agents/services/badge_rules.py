"""
Badge Creation Rules Engine.

Evaluates configurable rules against objects and creates/resolves badges.
Rules are defined per object type (project, task, order, bill, quote, vendor,
shipment, product, clientprofile, projectproposal, onboardingchecklist).

Owner routing maps role keys to UserRoleChoices values:
  - "owner" → OWNER (Michael / sales fallback)
  - "production_manager" → PRODUCTION_LEAD (Jana)
  - "project_manager" → PROJECT_MANAGER
  - "admin" → ADMIN (Jacqueline / finance)
  - "warehouse" → WAREHOUSE (Katie / logistics)
  - "design_lead" → DESIGN_LEAD
  - "super_admin" → SUPER_ADMIN (Andy / escalation target)

Each rule carries:
  rule_key:    unique machine key (used to prevent duplicates)
  badge_type:  "blocking" | "warning" | "info" | "bravo"
              (NB: spec uses "critical" — we map critical → "blocking")
  description: human-readable text shown to the badge owner
  check:       callable(obj) -> True if something is WRONG (badge needed)
  owner_role:  key into OWNER_ROLE_MAP for who owns this badge
  timing:      "real-time" (default, fires from post_save signals) or
              "periodic" (fires only from the daily Celery sweep)
  spec_id:     optional spec ID like "PRJ-001" for traceability
  options:     optional list of multiple-choice resolutions (interactive badges)

Important: blocking enforcement is currently kill-switched in
`has_blocking_badges` and `get_blocking_badges` (returns False/[]). New
critical/blocking rules in this file fire as ALERTS only — they do NOT
prevent stage transitions or any other workflow. Removing the two TEMP
KILL SWITCH lines flips the system back to enforcing. This is the
contract the team asked for: "create the badge but don't break other
flows; if the client asks, we can enable later."
"""

import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


def _disabled_rule_keys() -> set:
    """Read kill-switch list from settings each time so a runtime-edited
    setting (or test override) takes effect without a process restart."""
    return set(getattr(settings, "BADGE_RULES_DISABLED", []) or [])


# Maps role keys used in rules → UserRoleChoices values
OWNER_ROLE_MAP = {
    "owner": UserRoleChoices.OWNER,
    "production_manager": UserRoleChoices.PRODUCTION_LEAD,
    "project_manager": UserRoleChoices.PROJECT_MANAGER,
    "admin": UserRoleChoices.ADMIN,
    "design_lead": UserRoleChoices.DESIGN_LEAD,
    "warehouse": UserRoleChoices.WAREHOUSE,
    "super_admin": UserRoleChoices.SUPER_ADMIN,
    # Spec mentions a sales role (Michael); we don't have one, so fall
    # back to OWNER per agreed mapping. If a SALES role is added later,
    # update this single line.
    "sales": UserRoleChoices.OWNER,
}


# ---------------------------------------------------------------------------
# Object discriminators — `purchase_order.Order` and `client.Order` share
# the model_name "order" so all badge rules under the "order" key need to
# route to the right object type.
# ---------------------------------------------------------------------------


def _is_po(obj):
    """Check if obj is a purchase_order.Order (not client.Order)."""
    return obj._meta.app_label == "purchase_order"


def _is_co(obj):
    """Check if obj is a client.Order (not purchase_order.Order)."""
    return obj._meta.app_label == "client"


# ---------------------------------------------------------------------------
# Generic helpers reused across multiple rules
# ---------------------------------------------------------------------------


def _today():
    return timezone.now().date()


def _days_since(d):
    """Days between today and a date (or datetime). 0 if d is None."""
    if d is None:
        return 0
    if hasattr(d, "date"):
        d = d.date()
    return max(0, (_today() - d).days)


def is_manually_dismissed(rule_key, content_type, object_id) -> bool:
    """True if the user permanently dismissed this rule+object via POST /resolve/."""
    from ai_agents.models import Badge

    return Badge.objects.filter(
        content_type=content_type,
        object_id=object_id,
        rule_key=rule_key,
        resolved_at__isnull=False,
        resolution_data__manual_dismiss=True,
    ).exists()


def _safe_count(qs):
    """Defensive .count() that swallows DB errors so a buggy rule never
    propagates. Returns 0 on any failure."""
    try:
        return qs.count()
    except Exception:
        return 0


def _is_product_low_stock(product) -> bool:
    """Low-stock check — only for products with a defined alert threshold."""
    if product.alert_on_quantity is None:
        return False
    # Skip parent products (variants carry inventory); only trigger on leaf rows
    if product.parent_id is None and product.variants.exists():
        return False
    try:
        return int(product.quantity or 0) <= int(product.alert_on_quantity)
    except Exception:
        return False


def _is_product_out_of_stock(product) -> bool:
    """Out-of-stock check (quantity == 0). Same parent/variant guard."""
    if product.parent_id is None and product.variants.exists():
        return False
    try:
        return int(product.quantity or 0) == 0
    except Exception:
        return False


def _is_invoice_outstanding(bill):
    """Existing rule: bill is overdue by 14+ days."""
    if bill.status in ("paid", "cancelled", "deposited"):
        return False
    if bill.due_date is None:
        return False
    return (_today() - bill.due_date).days >= 14


def _is_invoice_past_due(bill) -> bool:
    """INV-004: sent/finalized, past due, no payment recorded."""
    if bill.status not in ("sent", "approved"):
        return False
    if bill.due_date is None:
        return False
    return _today() > bill.due_date


def _invoice_has_no_lines(bill) -> bool:
    """INV-001: no line items at all (across product/task/service/fee lines).

    Bill is the parent; Invoice (proxy) holds the reverse relations. Use
    getattr defensively because not every Bill subclass exposes every
    accessor.
    """
    for accessor in (
        "product_lines",
        "task_lines",
        "vendor_service_lines",
        "additional_fee_lines",
        "po_lines",
        "co_lines",
        "shipment_lines",
        "project_task_lines",
    ):
        rel = getattr(bill, accessor, None)
        if rel is not None and _safe_count(rel) > 0:
            return False
    return True


def _bill_references_undelivered_po(bill) -> bool:
    """INV-006: bill references a PO that is not delivered/completed.

    Walks the InvoicePOLine reverse relation (`purchase_order_lines`) on the
    Invoice proxy. Returns True if any linked PO has a status other than
    "delivered" / "completed".
    """
    rel = getattr(bill, "purchase_order_lines", None)
    if rel is None:
        return False
    try:
        for line in rel.filter(is_active=True).select_related("purchase_order"):
            po = line.purchase_order
            if po is None:
                continue
            if po.status not in ("delivered", "completed"):
                return True
    except Exception:
        return False
    return False


def _client_has_uninvoiced_billable_time(profile) -> bool:
    """INV-007: client has billable completed tasks with tracked time and no
    invoice line covering them. Reuses the project-level helper across every
    active project owned by this client.
    """
    user = getattr(profile, "user", None)
    if user is None:
        return False
    try:
        from project.models.project import Project

        projects = Project.objects.filter(client=user, is_active=True)
        for project in projects:
            if _project_uninvoiced_billable_time(project):
                return True
    except Exception:
        return False
    return False


def _proposal_age_days(proposal) -> int:
    """Days since the proposal was last sent/re-sent/followed-up, while it's
    still awaiting a response. Returns 0 for terminal or pre-send statuses so
    the badge check short-circuits.
    """
    open_statuses = {"sent", "re_sent", "pending", "review", "revision_requested"}
    if proposal.status not in open_statuses:
        return 0
    reference = (
        proposal.last_followup_at
        or proposal.re_sent_at
        or proposal.sent_at
        or proposal.pending_at
    )
    if reference is None:
        return 0
    delta = timezone.now() - reference
    return max(0, delta.days)


# --- Project helpers -------------------------------------------------------


def _project_all_tasks_complete(project) -> bool:
    """All tasks completed but project status is still active (PRJ-005)."""
    if project.status in ("completed", "cancelled", "archived", "billed", "paid"):
        return False
    tasks = project.tasks.all()
    if not tasks.exists():
        return False
    return not tasks.exclude(status__in=["completed", "cancelled", "archived"]).exists()


def _project_no_recent_activity(project, days: int) -> bool:
    """No task updates or time tracked in the last N days, project still active."""
    if project.status in ("completed", "cancelled", "archived"):
        return False
    cutoff = timezone.now() - timedelta(days=days)
    last_task_update = project.tasks.order_by("-updated_at").values_list(
        "updated_at", flat=True
    ).first()
    last_project_update = project.updated_at
    last = max(filter(None, [last_task_update, last_project_update]), default=None)
    if last is None:
        return False
    return last < cutoff


def _project_uninvoiced_billable_time(project) -> bool:
    """Billable tasks with tracked time but no invoice exists (PRJ-007)."""
    qs = project.tasks.filter(is_billable=True).exclude(timer_elapsed=timedelta(0))
    return qs.filter(billing__isnull=True).exists()


def _project_past_due(project) -> bool:
    """Past due_date and not completed (PRJ-008)."""
    if project.status in ("completed", "cancelled", "archived"):
        return False
    due = project.desired_due_date or project.est_end_date
    if due is None:
        return False
    return _today() > due


# --- Task helpers ----------------------------------------------------------


def _task_overdue(task) -> bool:
    """TSK-003: past due_at, not completed."""
    if task.status in ("completed", "cancelled", "archived"):
        return False
    if task.due_at is None:
        return False
    return timezone.now() > task.due_at


def _task_unassigned_vertical(task) -> bool:
    """Badge-4 / PROD-17: task vertical is ambiguous or unassigned."""
    if task.status in ("completed", "cancelled", "archived"):
        return False
    from project.task_vertical import (
        task_has_unassigned_vertical,
        vertical_confirmed_for_task,
    )

    return task_has_unassigned_vertical(
        task,
        vertical_confirmed=vertical_confirmed_for_task(task),
    )


def _task_billable_no_time(task) -> bool:
    """TSK-004: marked billable, 0 time tracked."""
    return bool(task.is_billable) and (task.timer_elapsed == timedelta(0))


def _task_billable_uninvoiced(task) -> bool:
    """TSK-005: billable, time tracked, not on any invoice."""
    if not task.is_billable:
        return False
    if task.timer_elapsed == timedelta(0):
        return False
    return task.billing_id is None


def _task_in_progress_stale(task) -> bool:
    """TSK-006: in_progress 7+ days with no updates."""
    if task.status != "in_progress":
        return False
    return _days_since(task.updated_at) >= 7


def _task_completed_with_open_subtasks(task) -> bool:
    """TSK-008: marked complete but subtasks still open."""
    if task.status != "completed":
        return False
    return task.subtasks.exclude(
        status__in=["completed", "cancelled", "archived"]
    ).exists()


def _task_ready_to_bill_no_files(task) -> bool:
    """TSK-011: production task ready to bill but no asset files attached.

    "ready to bill" maps to is_billable + status submitted/completed/billable.
    Uses ContentType to look up Assets attached to this task.
    """
    if not task.is_billable:
        return False
    if task.status not in ("submitted", "completed", "billable"):
        return False
    try:
        from library.models import Asset
        ct = ContentType.objects.get_for_model(task)
        return not Asset.objects.filter(content_type=ct, object_id=task.pk).exists()
    except Exception:
        return False


def _task_po_pending(task) -> bool:
    """TSK-010: production task linked to a PO that's still pending."""
    if task.purchase_order_id is None:
        return False
    try:
        return task.purchase_order.status in ("pending", "placed")
    except Exception:
        return False


def _xobj_billable_no_client(task) -> bool:
    """XOBJ-001: billable time tracked on task whose project has no client."""
    if not task.is_billable:
        return False
    if task.timer_elapsed == timedelta(0):
        return False
    if task.project_id is None:
        return False
    try:
        return task.project.client_id is None
    except Exception:
        return False


# --- Purchase Order helpers ------------------------------------------------


def _po_overdue(order) -> bool:
    """PO-005: past expected delivery, status not delivered/completed."""
    if not _is_po(order):
        return False
    if order.status in ("delivered", "returned", "cancelled"):
        return False
    if order.due_date is None:
        return False
    return _today() > order.due_date


def _po_partial_receipt_stale(order) -> bool:
    """PO-006: partial receipt for 7+ days."""
    if not _is_po(order):
        return False
    if order.status not in ("in_transit", "out_for_delivery", "accepted", "placed"):
        return False
    items = order.items.all()
    if not items.exists():
        return False
    has_partial = False
    has_full = True
    for it in items:
        if it.received_quantity > 0 and it.received_quantity < it.quantity:
            has_partial = True
        if it.received_quantity < it.quantity:
            has_full = False
    if has_full or not has_partial:
        return False
    return _days_since(order.placed_at) >= 7


def _po_no_shipping_cost(order) -> bool:
    """PO-007: no shipping cost AND vendor.charges_shipping=True."""
    if not _is_po(order):
        return False
    if not order.vendor_id:
        return False
    try:
        if not getattr(order.vendor, "charges_shipping", False):
            return False
    except Exception:
        return False
    return (order.shipping_cost or 0) == 0


def _po_pending_stale(order) -> bool:
    """PO-008: status pending for 5+ days."""
    if not _is_po(order):
        return False
    if order.status != "pending":
        return False
    return _days_since(order.pending_at) >= 5


def _po_zero_unit_cost(order) -> bool:
    """PO-003: any line item with $0 unit_cost."""
    if not _is_po(order):
        return False
    return order.items.filter(unit_cost=0).exists()


# --- Client Order helpers --------------------------------------------------


def _co_confirmed_no_po(co) -> bool:
    """CO-003: confirmed but no PO exists referencing this CO."""
    if not _is_co(co):
        return False
    if co.status not in ("confirmed", "in_progress"):
        return False
    try:
        from purchase_order.models import Order as PO
        return not PO.objects.filter(sale_order=co).exists()
    except Exception:
        return False


def _co_confirmed_no_shipment(co) -> bool:
    """CO-004: confirmed but no shipment created."""
    if not _is_co(co):
        return False
    if co.status not in ("confirmed", "in_progress"):
        return False
    try:
        return not co.shipments.exists()
    except Exception:
        return False


def _co_confirmed_no_fulfillment(co) -> bool:
    """CO-006: confirmed for 3+ days, no PO or shipment activity."""
    if not _is_co(co):
        return False
    if co.status != "confirmed":
        return False
    if _days_since(co.confirmed_at) < 3:
        return False
    has_po = False
    try:
        from purchase_order.models import Order as PO
        has_po = PO.objects.filter(sale_order=co).exists()
    except Exception:
        pass
    if has_po:
        return False
    try:
        if co.shipments.exists():
            return False
    except Exception:
        pass
    return True


def _co_total_zero(co) -> bool:
    """CO-005: items exist but total is $0."""
    if not _is_co(co):
        return False
    if not co.items.exists():
        return False
    total = sum(((i.unit_price or 0) * (i.quantity or 0)) for i in co.items.all())
    return total == 0


# --- Quote helpers ---------------------------------------------------------


def _quote_open_statuses():
    """Statuses where the client owes us a response (rules QT-003/004/005)."""
    return {"sent", "pending_review", "revision_requested"}


def _quote_age_since_send(quote) -> int:
    """Days since the quote was sent."""
    ref = getattr(quote, "sent_at", None)
    if ref is None:
        return 0
    return _days_since(ref)


def _quote_no_response_7d(quote) -> bool:
    if quote.status != "sent":
        return False
    return _quote_age_since_send(quote) >= 7


def _quote_expiring_soon(quote) -> bool:
    """QT-004: sent, expiry within 5 days."""
    if quote.status != "sent":
        return False
    if quote.expiry_date is None:
        return False
    delta = (quote.expiry_date - _today()).days
    return 0 <= delta <= 5


def _quote_expired(quote) -> bool:
    """QT-005: past expiry_date, status still sent."""
    if quote.status != "sent":
        return False
    if quote.expiry_date is None:
        return False
    return _today() > quote.expiry_date


def _quote_approved_not_converted(quote) -> bool:
    """QT-006: status approved, not yet converted."""
    if quote.status != "approved":
        return False
    return quote.converted_order_id is None


def _quote_line_no_pricing_rule(quote) -> bool:
    """QT-007: any line item whose category has no PricingRule."""
    try:
        from quoting.models import PricingRule
        for li in quote.line_items.all():
            if li.pricing_rule_id is None:
                if not PricingRule.objects.filter(
                    category=li.category, is_active=True
                ).exists():
                    return True
        return False
    except Exception:
        return False


def _quote_line_zero_cost(quote) -> bool:
    """QT-008: line item assembled_cost=0 and rule is not fixed_price/range."""
    for li in quote.line_items.all():
        if (li.assembled_cost or Decimal("0")) > 0:
            continue
        rule = li.pricing_rule
        if rule is None:
            continue
        rule_type = getattr(rule, "margin_type", None)
        if rule_type in ("fixed_price", "price_range"):
            continue
        return True
    return False


def _quote_multiple_active_versions(quote) -> bool:
    """QT-010: revision exists but original not rejected/expired."""
    open_statuses = _quote_open_statuses()
    if quote.parent_quote_id is None:
        return False
    try:
        return quote.parent_quote.status in open_statuses
    except Exception:
        return False


# --- Shipment helpers ------------------------------------------------------


def _shipment_pending_stale(shipment) -> bool:
    """SHP-007: pending for 3+ days."""
    if shipment.status != "pending":
        return False
    return _days_since(shipment.pending_at) >= 3


def _shipment_delivered_no_inventory(shipment) -> bool:
    """SHP-008: delivered but no StockMovement for any of its items."""
    if shipment.status != "delivered":
        return False
    items = list(shipment.items.all()) if hasattr(shipment, "items") else []
    if not items:
        return False
    try:
        from inventory.models import StockMovement
        ct = ContentType.objects.get_for_model(shipment)
        return not StockMovement.objects.filter(
            note__icontains=f"shipment={shipment.pk}"
        ).exists() and not StockMovement.objects.filter(
            performed_at__gte=shipment.delivered_at,
            product__in=[i.product_id for i in items if i.product_id],
        ).exists()
    except Exception:
        return False


# --- Inventory Product helpers ---------------------------------------------


def _product_active_orders_no_stock(product) -> bool:
    """INV-P-007: active client orders reference product but quantity is 0."""
    try:
        if int(product.quantity or 0) > 0:
            return False
    except Exception:
        return False
    try:
        active_states = ("pending", "confirmed", "in_progress")
        return product.co_items.filter(order__status__in=active_states).exists()
    except Exception:
        return False


def _product_low_stock_no_supplier(product) -> bool:
    """INV-P-008: alert threshold set but no supplier (can't reorder)."""
    if product.alert_on_quantity is None:
        return False
    return product.supplier_id is None


# --- Vendor helpers --------------------------------------------------------


def _vendor_no_services(vendor) -> bool:
    """VND-002: no services or pricing configured."""
    try:
        return not vendor.services.exists()
    except Exception:
        return False


def _vendor_old_open_pos(vendor) -> bool:
    """VND-003: open POs older than 30 days, not delivered."""
    try:
        from purchase_order.models import Order as PO
        cutoff = _today() - timedelta(days=30)
        return PO.objects.filter(
            vendor=vendor,
            order_date__lt=cutoff,
        ).exclude(
            status__in=["delivered", "returned", "cancelled"],
        ).exists()
    except Exception:
        return False


# --- Client (ClientProfile) helpers ----------------------------------------


def _client_outstanding_30d(profile) -> bool:
    """CLT-002: outstanding invoices past due 30+ days for this client."""
    try:
        from billing.models import Bill
        cutoff = _today() - timedelta(days=30)
        return Bill.objects.filter(
            client=profile.user,
            due_date__lt=cutoff,
        ).exclude(
            status__in=["paid", "cancelled", "deposited"],
        ).exists()
    except Exception:
        return False


def _client_no_recent_activity(profile) -> bool:
    """CLT-003: active projects but no activity in 30+ days."""
    try:
        from project.models import Project
        active = Project.objects.filter(client=profile.user).exclude(
            status__in=["completed", "cancelled", "archived"],
        )
        if not active.exists():
            return False
        cutoff = timezone.now() - timedelta(days=30)
        latest = active.order_by("-updated_at").values_list(
            "updated_at", flat=True
        ).first()
        if latest is None:
            return False
        return latest < cutoff
    except Exception:
        return False


# --- Cross-object helpers --------------------------------------------------


def _xobj_po_cancelled_co(po) -> bool:
    """XOBJ-002: PO linked to cancelled/deleted client order."""
    if not _is_po(po):
        return False
    if po.sale_order_id is None:
        return False
    try:
        return po.sale_order.status == "cancelled"
    except Exception:
        return True  # CO was hard-deleted


def _xobj_shipment_delivered_po_unreceived(shipment) -> bool:
    """XOBJ-003: shipment delivered but PO items still received_quantity=0."""
    if shipment.status != "delivered":
        return False
    if shipment.order_id is None:
        return False
    try:
        from purchase_order.models import Order as PO
        pos = PO.objects.filter(sale_order=shipment.order)
        for po in pos:
            if po.items.filter(received_quantity=0).exists():
                return True
        return False
    except Exception:
        return False


def _xobj_co_from_quote_no_po(co) -> bool:
    """XOBJ-004: CO converted from a quote, no PO after 3 days."""
    if not _is_co(co):
        return False
    if not hasattr(co, "source_quote"):
        # source_quote is a reverse from Quote.converted_order
        pass
    try:
        # Check whether any Quote.converted_order points to this CO
        from quoting.models import Quote
        if not Quote.objects.filter(converted_order=co).exists():
            return False
    except Exception:
        return False
    if _days_since(co.confirmed_at or co.created_at) < 3:
        return False
    try:
        from purchase_order.models import Order as PO
        return not PO.objects.filter(sale_order=co).exists()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Interactive option presets — reused across many rules
# ---------------------------------------------------------------------------


DEFER_OPTION = {
    "key": "defer_for_review",
    "label": "Flag for review later",
    "handler": "defer_badge",
    "args_schema": [
        {"name": "reason", "type": "string", "required": False, "label": "Reason (optional)"},
    ],
}

OPEN_IN_EDITOR = {
    "key": "open_in_editor",
    "label": "Open the record to fix the data",
    "handler": "open_in_editor",
    "args_schema": [],
}

REQUEST_VIA_BRAVO = {
    "key": "request_via_bravo",
    "label": "Ask Bravo to handle this",
    "handler": "request_via_bravo",
    "args_schema": [],
}

SNOOZE_7D = {
    "key": "snooze_7d",
    "label": "Snooze for 7 days",
    "handler": "snooze_badge",
    "args_schema": [
        {"name": "days", "type": "integer", "required": False, "label": "Days", "default": 7},
    ],
}


# ---------------------------------------------------------------------------
# Email badge helpers — used by gmailemail rule lambdas
# ---------------------------------------------------------------------------

def _is_internal_sender(email) -> bool:
    domain = (email.sender_email or "").split("@")[-1].lower() if "@" in (email.sender_email or "") else ""
    return domain in {"wearelfb.com", "lfbdesign.com"}


def _is_old_enough(email, minutes: int = 30) -> bool:
    from django.utils import timezone
    if not email.received_at:
        return True
    return (timezone.now() - email.received_at).total_seconds() > minutes * 60


def _get_escalation_role() -> str:
    import os
    email = os.environ.get("ESCALATION_USER_EMAIL", "")
    if email:
        return ["owner", "super_admin"]
    return "super_admin"


# ---------------------------------------------------------------------------
# F4 helpers — task completed but no shipment/billing data
# ---------------------------------------------------------------------------


def _task_completed_no_billing(task) -> bool:
    """F4: task completed + billable but no billing record attached."""
    if task.status not in ("completed", "submitted", "billable"):
        return False
    if not task.is_billable:
        return False
    return task.billing_id is None


# ---------------------------------------------------------------------------
# P1 helpers — stale opportunity (14 / 30 / 45 days)
# ---------------------------------------------------------------------------

_OPPORTUNITY_OPEN_STATUSES = {"new", "qualified", "proposal_requested"}


def _opportunity_age_days(opp) -> int:
    if opp.status not in _OPPORTUNITY_OPEN_STATUSES:
        return 0
    return _days_since(opp.created_at)


def _opportunity_stale_14d(opp) -> bool:
    return _opportunity_age_days(opp) >= 14


def _opportunity_stale_30d(opp) -> bool:
    return _opportunity_age_days(opp) >= 30


def _opportunity_stale_45d(opp) -> bool:
    return _opportunity_age_days(opp) >= 45


# ---------------------------------------------------------------------------
# P3 helpers — vague task/project name heuristic
# ---------------------------------------------------------------------------

import re as _re

_DELIVERABLE_KEYWORDS = {
    "reel", "reels", "shoot", "campaign", "rebrand", "logo", "flyer",
    "poster", "banner", "social", "email", "newsletter", "video", "photo",
    "design", "brochure", "package", "label", "website", "landing",
    "graphic", "illustration", "animation", "deck", "presentation",
    "production", "content", "strategy", "audit",
}

_TIME_PATTERN = _re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
    r"|january|february|march|april|june|july|august|september|october|november|december"
    r"|q1|q2|q3|q4|spring|summer|fall|autumn|winter"
    r"|2024|2025|2026|2027|weekly|monthly|annual|yearly)\b",
    _re.IGNORECASE,
)


def _is_vague_name(name: str) -> bool:
    """True if the name has no time reference AND no deliverable type keyword."""
    if not name or len(name.strip()) < 3:
        return False
    words = set(_re.findall(r"\w+", name.lower()))
    has_time = bool(_TIME_PATTERN.search(name))
    has_deliverable = bool(words & _DELIVERABLE_KEYWORDS)
    return not has_time and not has_deliverable


# ---------------------------------------------------------------------------
# S1 helpers — content item overdue
# ---------------------------------------------------------------------------


def _content_item_overdue(item) -> bool:
    """S1: past scheduled_at and not deployed/cancelled."""
    if item.status in ("deployed", "cancelled"):
        return False
    if item.scheduled_at is None:
        return False
    return timezone.now() > item.scheduled_at


# ---------------------------------------------------------------------------
# S2 helpers — client no response to ideation (ConceptBatch)
# ---------------------------------------------------------------------------


def _concept_batch_no_response(batch) -> bool:
    """S2: ConceptBatch sent 3+ days with no client response."""
    if batch.status != "sent":
        return False
    if batch.sent_at is None:
        return False
    return _days_since(batch.sent_at) >= 3


# ---------------------------------------------------------------------------
# S3 helpers — shoot checklist incomplete (48hr / 24hr warnings)
# ---------------------------------------------------------------------------


def _shoot_checklist_ratio(shoot) -> tuple:
    """Return (complete_count, total_count) for a shoot's checklist items."""
    try:
        items = list(shoot.checklist_items.all())
        total = len(items)
        complete = sum(1 for i in items if i.status in ("completed", "skipped"))
        return complete, total
    except Exception:
        return 0, 0


def _shoot_checklist_incomplete_48h(shoot) -> bool:
    """S3 (48hr): shoot date within next 2 days, checklist not 100%."""
    if shoot.status in ("completed", "cancelled"):
        return False
    from datetime import date as _date, timedelta
    today = _date.today()
    days_until = (shoot.date - today).days
    if days_until < 0 or days_until > 2:
        return False
    complete, total = _shoot_checklist_ratio(shoot)
    if total == 0:
        return False
    return complete < total


def _shoot_checklist_incomplete_24h(shoot) -> bool:
    """S3 (24hr): shoot date is tomorrow, checklist not 100%."""
    if shoot.status in ("completed", "cancelled"):
        return False
    from datetime import date as _date
    today = _date.today()
    days_until = (shoot.date - today).days
    if days_until != 1:
        return False
    complete, total = _shoot_checklist_ratio(shoot)
    if total == 0:
        return False
    return complete < total


# ---------------------------------------------------------------------------
# CT1 helpers — handoff stall (phase complete, billing/next phase not started)
# ---------------------------------------------------------------------------


def _project_handoff_stall(project) -> bool:
    """CT1: project in_progress, all tasks complete, but not yet billed/closed."""
    if project.status not in ("in_progress", "review"):
        return False
    tasks = project.tasks.all()
    if not tasks.exists():
        return False
    all_done = not tasks.exclude(
        status__in=["completed", "cancelled", "archived"]
    ).exists()
    if not all_done:
        return False
    # Not already billed or in a terminal state
    return project.status not in ("completed", "cancelled", "archived", "billed", "paid")


# ---------------------------------------------------------------------------
# Monday-morning badge helpers (timing="monday")
# These surface problems that accumulate over the week and are invisible
# until someone manually checks. Evaluated only by scan_monday_morning_badges.
# ---------------------------------------------------------------------------

_ACTIVE_PROJECT_STATUSES = {
    "pending", "owner_approved", "in_progress", "on_hold",
    "review", "revision", "approved", "billable", "billed",
}


def _project_stale_no_update(project, days: int = 7) -> bool:
    """True if active project has had no task or project update in `days` days."""
    if project.status not in _ACTIVE_PROJECT_STATUSES:
        return False
    cutoff = timezone.now() - timedelta(days=days)
    last_task_ts = (
        project.tasks.order_by("-updated_at")
        .values_list("updated_at", flat=True)
        .first()
    )
    candidates = [ts for ts in [last_task_ts, project.updated_at] if ts]
    last = max(candidates) if candidates else None
    return last is not None and last < cutoff


def _task_overdue_no_comment(task) -> bool:
    """Task past due_at with zero comments (nobody wrote why it slipped)."""
    if not task.due_at or task.due_at >= timezone.now():
        return False
    return not task.comments.exists()


def _content_item_client_unresponded(item, days: int = 5) -> bool:
    """ContentItem sitting in PENDING_CLIENT_REVIEW for 5+ days."""
    if item.status != "pending_client_review":
        return False
    if not item.pending_client_review_at:
        return False
    return item.pending_client_review_at < timezone.now() - timedelta(days=days)


def _po_past_lead_time(order) -> bool:
    """PO in SENT status whose days_since_placed exceeds vendor.lead_time_days."""
    from purchase_order.constants import OrderStatusChoices
    if order.status != OrderStatusChoices.SENT:
        return False
    if not getattr(order, "placed_at", None):
        return False
    lead = getattr(getattr(order, "vendor", None), "lead_time_days", None)
    if not lead:
        return False
    return order.days_since_placed > lead


def _bill_past_due(bill) -> bool:
    """Bill/Invoice past its due_date that has not been paid or cancelled."""
    from billing.constants import BillStatusChoices
    if bill.status in (
        BillStatusChoices.PAID,
        BillStatusChoices.DEPOSITED,
        BillStatusChoices.CANCELLED,
    ):
        return False
    return bool(bill.due_date) and bill.due_date < timezone.localdate()


def _content_past_publish_date(item) -> bool:
    """ContentItem whose scheduled_at is in the past but not yet deployed."""
    return (
        bool(item.scheduled_at)
        and item.status not in ("deployed", "cancelled")
        and item.scheduled_at < timezone.now()
    )


def _shoot_without_crew(shoot) -> bool:
    """Shoot in SCHEDULED status with no ShootCrew assignments."""
    from social.constants import ShootStatusChoices
    return (
        shoot.status == ShootStatusChoices.SCHEDULED
        and not shoot.crew.exists()
    )


def _task_forgotten_timer(task, hours: int = 8) -> bool:
    """Timer has been running for 8+ consecutive hours — probably forgotten."""
    if not task.is_timer_running or not task.timer_started_at:
        return False
    return task.timer_started_at < timezone.now() - timedelta(hours=hours)


# ---------------------------------------------------------------------------
# BADGE_RULES — full rule registry
#
# Keys are Django model_name lowercased. Multiple rules can target the same
# model. Where two apps share a model_name (purchase_order.Order and
# client.Order), the check lambdas use _is_po()/_is_co() to discriminate.
# ---------------------------------------------------------------------------

BADGE_RULES = {
    # ===========================================================
    # project.Project — PRJ-001 to PRJ-009
    # ===========================================================
    "project": [
        {
            "rule_key": "co_no_in_hands_date",
            "spec_id": "PRJ-004 (in-hands variant)",
            "badge_type": "blocking",
            "description": "In-hands date not set — cannot plan production timeline",
            "check": lambda obj: (
                obj.desired_due_date is None and obj.est_end_date is None
            ),
            "owner_role": "owner",
            "timing": "real-time",
            "options": [
                {
                    "key": "set_in_hands_date",
                    "label": "Set the in-hands date now",
                    "handler": "set_in_hands_date",
                    "args_schema": [
                        {"name": "date", "type": "date", "required": True, "label": "In-hands date"},
                    ],
                },
                {
                    "key": "use_estimated_end_date",
                    "label": "Use the estimated end date as in-hands",
                    "handler": "use_estimated_end_date",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "co_no_start_date",
            "spec_id": "PRJ-003",
            "badge_type": "warning",
            "description": "Project start date not set",
            "check": lambda obj: obj.start_date is None,
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "set_start_date",
                    "label": "Set the start date now",
                    "handler": "set_start_date",
                    "args_schema": [
                        {"name": "date", "type": "date", "required": True, "label": "Start date"},
                    ],
                },
                {
                    "key": "use_today",
                    "label": "Start today",
                    "handler": "set_start_date_today",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "prj_001",
            "spec_id": "PRJ-001",
            "badge_type": "blocking",
            "description": "No client assigned to project",
            "check": lambda obj: obj.client_id is None,
            # spec: "Routes to: Jana, Jacqueline"
            "owner_role": ["production_manager", "owner"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "prj_002",
            "spec_id": "PRJ-002",
            "badge_type": "warning",
            "description": "Project has no tasks created",
            "check": lambda obj: not obj.tasks.exists(),
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, REQUEST_VIA_BRAVO, DEFER_OPTION],
        },
        {
            "rule_key": "prj_004_due_date",
            "spec_id": "PRJ-004",
            "badge_type": "warning",
            "description": "Project missing due date",
            "check": lambda obj: obj.desired_due_date is None and obj.est_end_date is None,
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "prj_005",
            "spec_id": "PRJ-005",
            "badge_type": "info",
            "description": "All tasks complete — project may be ready to close",
            "check": _project_all_tasks_complete,
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "prj_006",
            "spec_id": "PRJ-006",
            "badge_type": "warning",
            "description": "No activity on this project in 14+ days",
            "check": lambda obj: _project_no_recent_activity(obj, days=14),
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "periodic",
            "options": [SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "prj_007",
            "spec_id": "PRJ-007",
            "badge_type": "warning",
            "description": "Uninvoiced billable time on this project",
            "check": _project_uninvoiced_billable_time,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, DEFER_OPTION],
        },
        {
            "rule_key": "prj_008",
            "spec_id": "PRJ-008",
            "badge_type": "blocking",
            "description": "Project is past its due date",
            "check": _project_past_due,
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "prj_009",
            "spec_id": "PRJ-009",
            "badge_type": "warning",
            "description": "Project has no assignee",
            "check": lambda obj: not obj.assignees.exists(),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "p3_vague_project_name",
            "spec_id": "P3",
            "badge_type": "info",
            "description": "Project name is too generic — add a time period or specific scope (e.g. 'Hattie B's June Social Reels' not 'Hattie B's Social')",
            "check": lambda obj: _is_vague_name(obj.name or ""),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "rename_project",
                    "label": "Rename project",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "keep_name",
                    "label": "Keep current name",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        {
            "rule_key": "ct1_handoff_stall",
            "spec_id": "CT1",
            "badge_type": "warning",
            "description": "All tasks complete — is this a billing milestone? Should production move to the next phase?",
            "check": _project_handoff_stall,
            "owner_role": ["admin", "owner"],
            "timing": "periodic",
            "options": [
                {
                    "key": "bill_for_phase",
                    "label": "Yes — bill for this phase",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "start_next_phase",
                    "label": "Yes — start next phase",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "waiting_on_client",
                    "label": "Not yet — waiting on client",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "prj_stale_no_update",
            "spec_id": "PRJ-STALE",
            "badge_type": "warning",
            "description": "Active project — no update in 7+ days",
            "check": _project_stale_no_update,
            "owner_role": ["assignee", "production_manager"],
            "timing": "monday",
            "options": [SNOOZE_7D, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # project.Task — TSK-001 to TSK-011, plus XOBJ-001
    # ===========================================================
    "task": [
        {
            "rule_key": "task_no_po",
            "spec_id": "TSK-010 (linked-PO variant)",
            "badge_type": "blocking",
            "description": "No purchase order linked — cannot track vendor production",
            # Only fire when the task is part of a customer order. A task with
            # no CO isn't necessarily a production task (could be design/admin)
            # and shouldn't require a PO.
            "check": lambda obj: (
                obj.customer_order_id is not None and obj.purchase_order_id is None
            ),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "link_existing_po",
                    "label": "Link to an existing PO",
                    "handler": "link_existing_po",
                    "args_schema": [
                        {"name": "po_id", "type": "integer", "required": True, "label": "Purchase Order ID"},
                    ],
                },
                {
                    "key": "create_po_via_bravo",
                    "label": "Ask Bravo to create a new PO",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "task_no_co",
            "spec_id": "TSK-012",
            "badge_type": "warning",
            "description": "Production task has no client order linked",
            "check": lambda obj: (
                obj.customer_order_id is None
                and obj.status not in ("completed", "cancelled", "archived")
                and bool(obj.is_billable)
            ),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "link_existing_co",
                    "label": "Link to an existing client order",
                    "handler": "link_existing_co",
                    "args_schema": [
                        {"name": "co_id", "type": "integer", "required": True, "label": "Client Order ID"},
                    ],
                },
                {
                    "key": "defer_for_review",
                    "label": "Defer — review later",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        {
            "rule_key": "tsk_001",
            "spec_id": "TSK-001",
            "badge_type": "warning",
            "description": "Task has no assignee",
            "check": lambda obj: obj.assignee_id is None,
            # spec: "Routes to: Project owner, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "real-time",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_002",
            "spec_id": "TSK-002",
            "badge_type": "warning",
            "description": "Task missing due date",
            "check": lambda obj: obj.due_at is None,
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "task_unassigned_vertical",
            "spec_id": "Badge-4/PROD-17",
            "badge_type": "warning",
            "description": "Task vertical is unassigned — select a category",
            "check": _task_unassigned_vertical,
            "owner_role": ["assignee", "production_manager"],
            "timing": "real-time",
            "options": [
                {
                    "key": "set_vertical",
                    "label": "Select vertical",
                    "handler": "resolve_set_vertical",
                    "args_schema": [
                        {
                            "name": "vertical",
                            "type": "string",
                            "required": True,
                            "label": "Vertical",
                        },
                    ],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "tsk_003",
            "spec_id": "TSK-003",
            "badge_type": "blocking",
            "description": "Task is overdue",
            "check": _task_overdue,
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_004",
            "spec_id": "TSK-004",
            "badge_type": "warning",
            "description": "Billable task with no time tracked",
            "check": _task_billable_no_time,
            "owner_role": "project_manager",
            "timing": "periodic",
            "options": [DEFER_OPTION],
        },
        {
            "rule_key": "tsk_005",
            "spec_id": "TSK-005",
            "badge_type": "warning",
            "description": "Billable task with tracked time — not yet invoiced",
            "check": _task_billable_uninvoiced,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_006",
            "spec_id": "TSK-006",
            "badge_type": "info",
            "description": "Task in progress for 7+ days with no updates",
            "check": _task_in_progress_stale,
            "owner_role": "project_manager",
            "timing": "periodic",
            "options": [DEFER_OPTION],
        },
        {
            "rule_key": "tsk_007",
            "spec_id": "TSK-007",
            "badge_type": "warning",
            "description": "Task is not linked to a project",
            "check": lambda obj: obj.project_id is None,
            # spec: "Routes to: Assignee, Jana"
            "owner_role": ["assignee", "production_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_008",
            "spec_id": "TSK-008",
            "badge_type": "warning",
            "description": "Task marked complete but subtasks still open",
            "check": _task_completed_with_open_subtasks,
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_009",
            "spec_id": "TSK-009",
            "badge_type": "info",
            "description": "Task has no description",
            "check": lambda obj: not (obj.description or "").strip(),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_010",
            "spec_id": "TSK-010",
            "badge_type": "info",
            "description": "Production task waiting on PO",
            "check": _task_po_pending,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [DEFER_OPTION],
        },
        {
            "rule_key": "tsk_011",
            "spec_id": "TSK-011",
            "badge_type": "warning",
            "description": "Task ready to bill with no files attached — Jacqueline needs files for audit",
            "check": _task_ready_to_bill_no_files,
            # spec: "Routes to: Assignee, Jacqueline"
            "owner_role": ["assignee", "admin"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "xobj_001",
            "spec_id": "XOBJ-001",
            "badge_type": "blocking",
            "description": "Billable time tracked but the project has no client — can't invoice",
            "check": _xobj_billable_no_client,
            # spec: "Routes to: Jana, Jacqueline"
            "owner_role": ["production_manager", "owner"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "f4_task_no_shipment_billing",
            "spec_id": "F4",
            "badge_type": "warning",
            "description": "Task completed but has no shipment or billing data attached",
            "check": _task_completed_no_billing,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [
                {
                    "key": "open_and_attach",
                    "label": "Open task and attach billing/shipment data",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "not_applicable",
                    "label": "Not applicable — dismiss",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        {
            "rule_key": "p3_vague_task_name",
            "spec_id": "P3",
            "badge_type": "info",
            "description": "Task name is too generic — add a time period or specific deliverable type",
            "check": lambda obj: _is_vague_name(obj.name or ""),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "rename_task",
                    "label": "Rename task",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "keep_name",
                    "label": "Keep current name",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "tsk_overdue_no_comment",
            "spec_id": "TSK-STALE",
            "badge_type": "blocking",
            "description": "Task is overdue with no comment explaining the delay",
            "check": _task_overdue_no_comment,
            "owner_role": ["assignee", "production_manager"],
            "timing": "monday",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "tsk_forgotten_timer",
            "spec_id": "TSK-TIMER",
            "badge_type": "warning",
            "description": "Timer has been running 8+ hours — did you forget to stop it?",
            "check": _task_forgotten_timer,
            "owner_role": ["assignee", "production_manager"],
            "timing": "periodic",
            "options": [DEFER_OPTION],
        },
    ],

    # ===========================================================
    # purchase_order.Order + client.Order — share model_name "order"
    # PO-001 to PO-009 (PO), CO-001 to CO-006 (CO), XOBJ-002, XOBJ-004
    # ===========================================================
    "order": [
        # ----- Purchase Order rules -----
        {
            "rule_key": "po_no_line_items",
            "spec_id": "PO-002",
            "badge_type": "blocking",
            "description": "Purchase order has no line items",
            "check": lambda obj: _is_po(obj) and not obj.items.exists(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [
                OPEN_IN_EDITOR,
                {
                    "key": "cancel_po",
                    "label": "Cancel this PO",
                    "handler": "cancel_order",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "po_001",
            "spec_id": "PO-001",
            "badge_type": "blocking",
            "description": "Purchase order has no vendor",
            "check": lambda obj: _is_po(obj) and obj.vendor_id is None,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_003",
            "spec_id": "PO-003",
            "badge_type": "warning",
            "description": "PO has line item with $0 unit cost",
            "check": _po_zero_unit_cost,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_004",
            "spec_id": "PO-004",
            "badge_type": "warning",
            "description": "PO not linked to a client order",
            "check": lambda obj: _is_po(obj) and obj.sale_order_id is None,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "link_existing_co",
                    "label": "Link to an existing CO",
                    "handler": "link_existing_co",
                    "args_schema": [
                        {"name": "co_id", "type": "integer", "required": True, "label": "Client Order ID"},
                    ],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "po_005",
            "spec_id": "PO-005",
            "badge_type": "blocking",
            "description": "PO is overdue from vendor",
            "check": _po_overdue,
            # spec: "Routes to: Jana, Katie"
            "owner_role": ["production_manager", "project_manager"],
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_006",
            "spec_id": "PO-006",
            "badge_type": "warning",
            "description": "PO partially received for 7+ days",
            "check": _po_partial_receipt_stale,
            "owner_role": "warehouse",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_007",
            "spec_id": "PO-007",
            "badge_type": "info",
            "description": "PO missing shipping cost (vendor typically charges shipping)",
            "check": _po_no_shipping_cost,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_008",
            "spec_id": "PO-008",
            "badge_type": "warning",
            "description": "PO has been pending for 5+ days",
            "check": _po_pending_stale,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "po_009",
            "spec_id": "PO-009",
            "badge_type": "warning",
            "description": "PO ordered but has no expected delivery date",
            "check": lambda obj: _is_po(obj) and obj.due_date is None and obj.status in ("placed", "accepted", "in_transit"),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "xobj_002",
            "spec_id": "XOBJ-002",
            "badge_type": "warning",
            "description": "PO linked to a cancelled client order",
            "check": _xobj_po_cancelled_co,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },

        # ----- Client Order rules -----
        {
            "rule_key": "co_no_items",
            "spec_id": "CO-002",
            "badge_type": "blocking",
            "description": "Client order has no line items — add products before activating",
            "check": lambda obj: _is_co(obj) and not obj.items.exists(),
            "owner_role": "owner",
            "timing": "real-time",
            "options": [
                OPEN_IN_EDITOR,
                {
                    "key": "cancel_co",
                    "label": "Cancel this CO",
                    "handler": "cancel_order",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "co_low_confidence",
            "spec_id": "(internal)",
            "badge_type": "warning",
            "description": "AI extraction confidence is low — review required",
            "check": lambda obj: (
                _is_co(obj)
                and (obj.ai_processing_notes or {}).get("confidence") == "low"
            ),
            "owner_role": "owner",
            "timing": "real-time",
            "options": [
                {
                    "key": "confirm_extraction",
                    "label": "I have reviewed — extraction looks correct",
                    "handler": "mark_reviewed",
                    "args_schema": [],
                },
                OPEN_IN_EDITOR,
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "co_001",
            "spec_id": "CO-001",
            "badge_type": "warning",
            "description": "Client order missing ship-to address",
            "check": lambda obj: _is_co(obj) and obj.ship_to_address_id is None,
            # spec: "Routes to: Jana, Katie"
            "owner_role": ["production_manager", "project_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "co_003",
            "spec_id": "CO-003",
            "badge_type": "warning",
            "description": "Confirmed order has no purchase order",
            "check": _co_confirmed_no_po,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "co_004",
            "spec_id": "CO-004",
            "badge_type": "warning",
            "description": "Confirmed order has no shipment",
            "check": _co_confirmed_no_shipment,
            # spec: "Routes to: Jana, Katie"
            "owner_role": ["production_manager", "project_manager"],
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "co_005",
            "spec_id": "CO-005",
            "badge_type": "warning",
            "description": "Client order total is $0",
            "check": _co_total_zero,
            # spec: "Routes to: Jana, Jacqueline"
            "owner_role": ["production_manager", "owner"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "co_006",
            "spec_id": "CO-006",
            "badge_type": "warning",
            "description": "No activity has been made on this CO",
            "check": _co_confirmed_no_fulfillment,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "co_no_task",
            "spec_id": "(internal — replaces legacy task_no_co)",
            "badge_type": "warning",
            "description": "Client order has no production task linked",
            "check": lambda obj: _is_co(obj) and not obj.tasks.exists(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [
                {
                    "key": "create_production_task",
                    "label": "Ask Bravo to create a production task",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                OPEN_IN_EDITOR,
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "xobj_004",
            "spec_id": "XOBJ-004",
            "badge_type": "warning",
            "description": "Order from quote has no PO — vendor order may be needed",
            "check": _xobj_co_from_quote_no_po,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "vendor_unreachable",
            "spec_id": "C19",
            "badge_type": "warning",
            "description": "PO has had 2+ follow-ups with no vendor response",
            "check": lambda obj: (
                _is_po(obj)
                and obj.followup_attempts >= 2
                and obj.status == "sent"
            ),
            "owner_role": ["production_manager", "owner"],
            "timing": "periodic",
            "options": [
                REQUEST_VIA_BRAVO,
                {
                    "key": "escalate_phone",
                    "label": "Escalate: phone call",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "alternate_vendor",
                    "label": "Find alternate vendor",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "po_past_lead_time",
            "spec_id": "PO-LEAD",
            "badge_type": "blocking",
            "description": "PO sent to vendor but no confirmation within vendor lead time",
            "check": lambda obj: _is_po(obj) and _po_past_lead_time(obj),
            "owner_role": ["production_manager", "admin"],
            "timing": "monday",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # billing.Bill — INV-001 to INV-008
    # ===========================================================
    "bill": [
        {
            "rule_key": "bill_no_co_reference",
            "spec_id": "(internal)",
            "badge_type": "blocking",
            "description": "Invoice has no client order reference",
            "check": lambda obj: obj.order_id is None,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [
                {
                    "key": "link_existing_co",
                    "label": "Link to an existing CO",
                    "handler": "link_bill_to_co",
                    "args_schema": [
                        {"name": "co_id", "type": "integer", "required": True, "label": "Client Order ID"},
                    ],
                },
                {
                    "key": "mark_standalone",
                    "label": "Standalone invoice (no CO needed)",
                    "handler": "mark_reviewed",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "bill_outstanding_14_days",
            "spec_id": "(internal — wider than INV-004)",
            "badge_type": "warning",
            "description": "Invoice outstanding for 14+ days",
            "check": _is_invoice_outstanding,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [
                REQUEST_VIA_BRAVO,
                SNOOZE_7D,
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "inv_001",
            "spec_id": "INV-001",
            "badge_type": "blocking",
            "description": "Invoice has no line items",
            "check": _invoice_has_no_lines,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_002",
            "spec_id": "INV-002",
            "badge_type": "blocking",
            "description": "Invoice has no client assigned",
            "check": lambda obj: obj.client_id is None,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_003",
            "spec_id": "INV-003",
            "badge_type": "warning",
            "description": "Invoice total is $0",
            "check": lambda obj: (obj.total_amount or 0) == 0,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_004",
            "spec_id": "INV-004",
            "badge_type": "blocking",
            "description": "Invoice is past due — payment outstanding",
            "check": _is_invoice_past_due,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "inv_005",
            "spec_id": "INV-005",
            "badge_type": "warning",
            "description": "Invoice missing billing address",
            "check": lambda obj: obj.billing_address_id is None,
            "owner_role": "admin",
            "timing": "real-time",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_008",
            "spec_id": "INV-008",
            "badge_type": "warning",
            "description": "Draft invoice sitting unsent for 14+ days",
            "check": lambda obj: obj.status == "draft" and _days_since(obj.draft_at) >= 14,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_006",
            "spec_id": "INV-006",
            "badge_type": "info",
            "description": "Invoice references PO that is not yet fulfilled",
            "check": _bill_references_undelivered_po,
            # spec: "Routes to: Jana, Jacqueline"
            "owner_role": ["production_manager", "owner"],
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "inv_past_due",
            "spec_id": "INV-PAST-DUE",
            "badge_type": "blocking",
            "description": "Invoice is past due — payment not received",
            "check": _bill_past_due,
            "owner_role": "admin",
            "timing": "monday",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # quoting.Quote — QT-001 to QT-010
    # ===========================================================
    "quote": [
        {
            "rule_key": "qt_001",
            "spec_id": "QT-001",
            "badge_type": "blocking",
            "description": "Quote has no line items",
            "check": lambda obj: not obj.line_items.exists(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_002",
            "spec_id": "QT-002",
            "badge_type": "warning",
            "description": "Quote total is $0 — check line items",
            "check": lambda obj: obj.line_items.exists() and (obj.total or 0) == 0,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_003",
            "spec_id": "QT-003",
            "badge_type": "warning",
            "description": "Quote sent — no client response in 7+ days",
            "check": _quote_no_response_7d,
            # spec: "Routes to: Jana, Michael"
            "owner_role": ["production_manager", "owner"],
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "qt_004",
            "spec_id": "QT-004",
            "badge_type": "warning",
            "description": "Quote expires within 5 days",
            "check": _quote_expiring_soon,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_005",
            "spec_id": "QT-005",
            "badge_type": "blocking",
            "description": "Quote has expired — follow up or close",
            "check": _quote_expired,
            # spec: "Routes to: Jana, Michael"
            "owner_role": ["production_manager", "owner"],
            "timing": "periodic",
            "options": [
                REQUEST_VIA_BRAVO,
                {
                    "key": "mark_lost",
                    "label": "Mark quote as lost",
                    "handler": "mark_proposal_lost",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "qt_006",
            "spec_id": "QT-006",
            "badge_type": "warning",
            "description": "Approved quote not yet converted to order",
            "check": _quote_approved_not_converted,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_007",
            "spec_id": "QT-007",
            "badge_type": "warning",
            "description": "Quote has line item with no matching pricing rule — price set manually",
            "check": _quote_line_no_pricing_rule,
            # spec: "Routes to: Jana, Jacqueline"
            "owner_role": ["production_manager", "owner"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_008",
            "spec_id": "QT-008",
            "badge_type": "warning",
            "description": "Quote line has $0 cost — check components",
            "check": _quote_line_zero_cost,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_009",
            "spec_id": "QT-009",
            "badge_type": "info",
            "description": "Quote has no client message",
            "check": lambda obj: not (obj.client_message or "").strip(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "qt_010",
            "spec_id": "QT-010",
            "badge_type": "info",
            "description": "Multiple active versions of this quote — older version still open",
            "check": _quote_multiple_active_versions,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # client.Shipment — SHP-001 to SHP-008 (SHP-003/006 deferred)
    # ===========================================================
    "shipment": [
        {
            "rule_key": "shp_001",
            "spec_id": "SHP-001",
            "badge_type": "warning",
            "description": "ShipStation shipment has no tracking number",
            "check": lambda obj: bool(obj.is_shipstation_order) and not (obj.tracking_number or ""),
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "shp_002",
            "spec_id": "SHP-002",
            "badge_type": "warning",
            "description": "Shipment missing carrier info",
            "check": lambda obj: not (obj.ship_via or "").strip(),
            "owner_role": "warehouse",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "shp_004",
            "spec_id": "SHP-004",
            "badge_type": "blocking",
            "description": "Shipment has no items",
            "check": lambda obj: not obj.items.exists(),
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "shp_005",
            "spec_id": "SHP-005",
            "badge_type": "blocking",
            "description": "Shipment missing destination address",
            "check": lambda obj: obj.ship_to_address_id is None,
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "shp_007",
            "spec_id": "SHP-007",
            "badge_type": "warning",
            "description": "Shipment pending for 3+ days",
            "check": _shipment_pending_stale,
            "owner_role": "warehouse",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "shp_008",
            "spec_id": "SHP-008",
            "badge_type": "warning",
            "description": "Shipment delivered but inventory not updated",
            "check": _shipment_delivered_no_inventory,
            "owner_role": "warehouse",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "xobj_003",
            "spec_id": "XOBJ-003",
            "badge_type": "warning",
            "description": "Shipment delivered but PO items not checked in",
            "check": _xobj_shipment_delivered_po_unreceived,
            "owner_role": "warehouse",
            "timing": "periodic",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # inventory.Product — INV-P-001 to INV-P-008
    # ===========================================================
    "product": [
        {
            "rule_key": "product_low_stock",
            "spec_id": "INV-P-001",
            "badge_type": "blocking",
            "description": "Stock at or below reorder threshold — reorder now",
            "check": _is_product_low_stock,
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "real-time",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_002",
            "spec_id": "INV-P-002",
            "badge_type": "blocking",
            "description": "Out of stock",
            "check": _is_product_out_of_stock,
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "real-time",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_003",
            "spec_id": "INV-P-003",
            "badge_type": "warning",
            "description": "Product has no vendor assigned",
            "check": lambda obj: obj.supplier_id is None,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_004",
            "spec_id": "INV-P-004",
            "badge_type": "warning",
            "description": "Product has no cost on file",
            "check": lambda obj: obj.unit_cost is None or obj.unit_cost == 0,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_005",
            "spec_id": "INV-P-005",
            "badge_type": "info",
            "description": "Product has no category — pricing rules won't match",
            "check": lambda obj: not (obj.category or "").strip(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_006",
            "spec_id": "INV-P-006",
            "badge_type": "info",
            "description": "Product has no SKU",
            "check": lambda obj: not (obj.sku or "").strip(),
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_007",
            "spec_id": "INV-P-007",
            "badge_type": "blocking",
            "description": "Active client orders for this product but stock is 0",
            "check": _product_active_orders_no_stock,
            # spec: "Routes to: Katie, Jana"
            "owner_role": ["project_manager", "production_manager"],
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "inv_p_008",
            "spec_id": "INV-P-008",
            "badge_type": "warning",
            "description": "Low-stock alert configured but no vendor — can't create reorder PO",
            "check": _product_low_stock_no_supplier,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # purchase_order.Vendor — VND-001 to VND-003
    # ===========================================================
    "vendor": [
        {
            "rule_key": "vnd_001",
            "spec_id": "VND-001",
            "badge_type": "info",
            "description": "Vendor has no lead time set — reorder estimates inaccurate",
            "check": lambda obj: obj.lead_time_days is None,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "vnd_002",
            "spec_id": "VND-002",
            "badge_type": "warning",
            "description": "Vendor has no services or pricing configured",
            "check": _vendor_no_services,
            "owner_role": "production_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "vnd_003",
            "spec_id": "VND-003",
            "badge_type": "warning",
            "description": "Vendor has POs open for 30+ days",
            "check": _vendor_old_open_pos,
            "owner_role": "production_manager",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # client.ClientProfile — CLT-001 to CLT-003
    # ===========================================================
    "clientprofile": [
        {
            "rule_key": "clt_001",
            "spec_id": "CLT-001",
            "badge_type": "warning",
            "description": "Client has no address on file",
            "check": lambda obj: not (obj.address or "").strip(),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
        {
            "rule_key": "clt_002",
            "spec_id": "CLT-002",
            "badge_type": "blocking",
            "description": "Client has invoices outstanding 30+ days",
            "check": _client_outstanding_30d,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "clt_003",
            "spec_id": "CLT-003",
            "badge_type": "info",
            "description": "Client has active projects but no activity in 30+ days",
            "check": _client_no_recent_activity,
            # spec: "Routes to: Jana, Michael"
            "owner_role": ["production_manager", "owner"],
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "inv_007",
            "spec_id": "INV-007",
            "badge_type": "warning",
            "description": "Client has uninvoiced billable time across active projects",
            "check": _client_has_uninvoiced_billable_time,
            "owner_role": "admin",
            "timing": "periodic",
            "options": [REQUEST_VIA_BRAVO, OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],

    # ===========================================================
    # project.ProjectProposal — internal proposal aging (kept as-is)
    # ===========================================================
    "projectproposal": [
        {
            "rule_key": "proposal_aging_7d",
            "spec_id": "(internal)",
            "badge_type": "info",
            "description": "Proposal sent 7+ days ago with no response — consider a check-in",
            "check": lambda obj: _proposal_age_days(obj) >= 7,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "send_followup",
                    "label": "Ask Bravo to send a follow-up",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                SNOOZE_7D,
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "proposal_aging_14d",
            "spec_id": "(internal)",
            "badge_type": "warning",
            "description": "Proposal sent 14+ days ago with no response — follow up",
            "check": lambda obj: _proposal_age_days(obj) >= 14,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "send_followup",
                    "label": "Ask Bravo to send a follow-up",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "mark_lost",
                    "label": "Mark proposal as lost",
                    "handler": "mark_proposal_lost",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "proposal_aging_21d",
            "spec_id": "(internal)",
            "badge_type": "blocking",
            "description": "Proposal sent 21+ days ago with no response — follow up or archive",
            "check": lambda obj: _proposal_age_days(obj) >= 21,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "send_followup",
                    "label": "Ask Bravo to send a final follow-up",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "mark_lost",
                    "label": "Mark proposal as lost",
                    "handler": "mark_proposal_lost",
                    "args_schema": [],
                },
                {
                    "key": "archive_proposal",
                    "label": "Archive the proposal",
                    "handler": "archive_proposal",
                    "args_schema": [],
                },
            ],
        },
    ],

    # ===========================================================
    # client.OnboardingChecklist — kept as-is
    # ===========================================================
    "onboardingchecklist": [
        {
            "rule_key": "onboarding_incomplete",
            "spec_id": "(internal)",
            "badge_type": "info",
            "description": "Client onboarding has open steps — collect what's missing so they're fully set up.",
            "check": lambda obj: not obj.is_complete and bool(obj.pending_steps()),
            "owner_role": "project_manager",
            "timing": "real-time",
            "options": [DEFER_OPTION],
        },
    ],
    # ===========================================================
    # integration.GmailEmail — EMAIL-001 to EMAIL-002
    # ===========================================================
    "gmailemail": [
        {
            "rule_key": "email_unrouted",
            "spec_id": "EMAIL-001",
            "badge_type": "warning",
            "description": "Unrouted email needs manual routing to a project.",
            "description_fn": lambda email: (
                f"Email from {email.sender_name or email.sender_email} "
                f"({email.sender_email}) about '{(email.subject or 'No subject')[:80]}' — "
                f"received {email.received_at.strftime('%b %d %H:%M') if email.received_at else 'unknown'}. "
                + (
                    f"Could not determine which project. Possible projects: {email.possible_projects}"
                    if email.possible_projects
                    else "Sender not recognized as a client contact."
                )
            ),
            "check": lambda email: (
                email.routing_status == "unrouted"
                and not email.is_outbound
                and not _is_internal_sender(email)
                and _is_old_enough(email, minutes=30)
            ),
            "owner_role": _get_escalation_role(),
            "timing": "periodic",
            "auto_resolve": lambda email: email.routing_status in (
                "auto_routed", "manually_routed", "dismissed",
            ),
            "options": [
                {
                    "key": "route_to_project",
                    "label": "Route to project",
                    "handler": "route_email_to_project",
                    "args_schema": [
                        {"name": "project_id", "type": "integer", "required": True, "label": "Project"},
                    ],
                },
                {
                    "key": "dismiss_email",
                    "label": "Dismiss",
                    "handler": "dismiss_email",
                    "args_schema": [],
                },
                {
                    "key": "snooze_24h",
                    "label": "Snooze 24 hours",
                    "handler": "snooze_badge",
                    "args_schema": [
                        {"name": "days", "type": "integer", "required": False, "label": "Days", "default": 1},
                    ],
                },
            ],
        },
        {
            "rule_key": "email_digest_failed",
            "spec_id": "EMAIL-002",
            "badge_type": "info",
            "description": "Email was routed but AI digest hasn't run yet.",
            "description_fn": lambda email: (
                f"Email from {email.sender_name or email.sender_email} was routed to "
                f"{email.project.name if email.project else 'unknown project'} but hasn't been "
                f"digested into tasks yet."
            ),
            "check": lambda email: (
                email.routing_status == "auto_routed"
                and not email.task_processed
                and _is_old_enough(email, minutes=60)
            ),
            "owner_role": "project_manager",
            "timing": "periodic",
            "auto_resolve": lambda email: email.task_processed,
            "options": [
                {
                    "key": "retry_digest",
                    "label": "Retry AI processing",
                    "handler": "retry_email_digest",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
    ],

    # ===========================================================
    # project.Opportunity — P1: Stale Opportunity (tiered 14 / 30 / 45 days)
    # ===========================================================
    "opportunity": [
        {
            "rule_key": "p1_stale_opp_14d",
            "spec_id": "P1 (nudge)",
            "badge_type": "info",
            "description_fn": lambda obj: (
                f"Opportunity '{obj.title}' has been open for {_opportunity_age_days(obj)} days. Still pursuing?"
            ),
            "description": "Opportunity open 14+ days — still pursuing?",
            "check": _opportunity_stale_14d,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "still_pursuing",
                    "label": "Still pursuing",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
                {
                    "key": "convert_to_project",
                    "label": "Approve — convert to project",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "declare_dead",
                    "label": "Declare dead",
                    "handler": "request_via_bravo",
                    "args_schema": [
                        {"name": "reason", "type": "string", "required": False, "label": "Reason"},
                    ],
                },
            ],
        },
        {
            "rule_key": "p1_stale_opp_30d",
            "spec_id": "P1 (warning)",
            "badge_type": "warning",
            "description_fn": lambda obj: (
                f"Opportunity '{obj.title}' — {_opportunity_age_days(obj)} days, no decision. Follow up or close?"
            ),
            "description": "Opportunity open 30+ days — follow up or close",
            "check": _opportunity_stale_30d,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "still_pursuing",
                    "label": "Still pursuing",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
                {
                    "key": "convert_to_project",
                    "label": "Approve — convert to project",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "declare_dead",
                    "label": "Declare dead",
                    "handler": "request_via_bravo",
                    "args_schema": [
                        {"name": "reason", "type": "string", "required": False, "label": "Reason"},
                    ],
                },
            ],
        },
        {
            "rule_key": "p1_stale_opp_45d",
            "spec_id": "P1 (critical)",
            "badge_type": "blocking",
            "description_fn": lambda obj: (
                f"Opportunity '{obj.title}' — {_opportunity_age_days(obj)} days. Approve, close, or declare dead."
            ),
            "description": "Opportunity open 45+ days — approve, close, or declare dead",
            "check": _opportunity_stale_45d,
            "owner_role": "owner",
            "timing": "periodic",
            "options": [
                {
                    "key": "convert_to_project",
                    "label": "Approve — convert to project",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "declare_dead",
                    "label": "Declare dead",
                    "handler": "request_via_bravo",
                    "args_schema": [
                        {"name": "reason", "type": "string", "required": False, "label": "Reason"},
                    ],
                },
                DEFER_OPTION,
            ],
        },
    ],

    # ===========================================================
    # social.ContentItem — S1: Content Overdue
    # ===========================================================
    "contentitem": [
        {
            "rule_key": "s1_content_overdue",
            "spec_id": "S1",
            "badge_type": "warning",
            "description_fn": lambda obj: (
                f"Content '{obj.title}' for {obj.client.name if obj.client_id else 'unknown client'} "
                f"was scheduled for {obj.scheduled_at.strftime('%b %d') if obj.scheduled_at else '?'} and hasn't been posted."
            ),
            "description": "Content item past its scheduled post date and not deployed",
            "check": _content_item_overdue,
            "owner_role": ["project_manager", "design_lead"],
            "timing": "periodic",
            "options": [
                {
                    "key": "mark_as_posted",
                    "label": "Mark as posted",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "reschedule",
                    "label": "Reschedule",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "cancel_post",
                    "label": "Cancel post",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
            ],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "content_client_unresponded",
            "spec_id": "CNT-UNR",
            "badge_type": "warning",
            "description": "Content sent to client — no response in 5+ days",
            "check": _content_item_client_unresponded,
            "owner_role": ["assignee", "production_manager"],
            "timing": "monday",
            "options": [SNOOZE_7D, DEFER_OPTION],
        },
        {
            "rule_key": "content_past_publish_date",
            "spec_id": "CNT-PPD",
            "badge_type": "blocking",
            "description": "Content is past its scheduled publish date and not deployed",
            "check": _content_past_publish_date,
            "owner_role": ["assignee", "production_manager"],
            "timing": "monday",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],
    # ===========================================================
    "conceptbatch": [
        {
            "rule_key": "s2_concept_no_response",
            "spec_id": "S2",
            "badge_type": "warning",
            "description_fn": lambda obj: (
                f"{obj.concepts.count() if hasattr(obj, 'concepts') else '?'} concepts sent to "
                f"{obj.client.name if obj.client_id else 'client'} on "
                f"{obj.sent_at.strftime('%b %d') if obj.sent_at else '?'} — "
                f"no response after {_days_since(obj.sent_at)} days. Follow up?"
            ),
            "description": "Concepts sent to client 3+ days ago with no response",
            "check": _concept_batch_no_response,
            "owner_role": "project_manager",
            "timing": "periodic",
            "options": [
                {
                    "key": "send_reminder",
                    "label": "Send reminder",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "follow_up_manually",
                    "label": "Follow up manually",
                    "handler": "defer_badge",
                    "args_schema": [],
                },
                {
                    "key": "extend_deadline",
                    "label": "Extend deadline",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
            ],
        },
    ],

    # ===========================================================
    # social.Shoot — S3: Shoot Checklist Incomplete (48hr + 24hr)
    # ===========================================================
    "shoot": [
        {
            "rule_key": "s3_checklist_48h",
            "spec_id": "S3 (48hr)",
            "badge_type": "warning",
            "description_fn": lambda obj: (
                f"Shoot '{obj.location}' in 2 days — "
                f"checklist {_shoot_checklist_ratio(obj)[0]}/{_shoot_checklist_ratio(obj)[1]} complete. Review and finish prep."
            ),
            "description": "Shoot in 2 days — checklist incomplete",
            "check": _shoot_checklist_incomplete_48h,
            "owner_role": ["design_lead", "project_manager"],
            "timing": "periodic",
            "options": [
                {
                    "key": "open_checklist",
                    "label": "Open checklist",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "postpone_shoot",
                    "label": "Postpone shoot",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
            ],
        },
        {
            "rule_key": "s3_checklist_24h",
            "spec_id": "S3 (24hr)",
            "badge_type": "blocking",
            "description_fn": lambda obj: (
                f"Shoot '{obj.location}' TOMORROW — "
                f"checklist {_shoot_checklist_ratio(obj)[0]}/{_shoot_checklist_ratio(obj)[1]} complete. Final readiness check."
            ),
            "description": "Shoot TOMORROW — checklist still incomplete",
            "check": _shoot_checklist_incomplete_24h,
            "owner_role": "project_manager",
            "timing": "periodic",
            "options": [
                {
                    "key": "open_checklist",
                    "label": "Open checklist",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "postpone_shoot",
                    "label": "Postpone shoot",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
            ],
        },
        # --- Monday-morning rules ---
        {
            "rule_key": "shoot_no_crew",
            "spec_id": "SHOOT-CREW",
            "badge_type": "blocking",
            "description": "Shoot is scheduled but has no crew assigned",
            "check": _shoot_without_crew,
            "owner_role": ["assignee", "production_manager"],
            "timing": "monday",
            "options": [OPEN_IN_EDITOR, DEFER_OPTION],
        },
    ],
}


# ---------------------------------------------------------------------------
# Public registry helpers
# ---------------------------------------------------------------------------


def get_rule(rule_key: str):
    """Return the rule dict for a given rule_key, or None if not found."""
    for rules in BADGE_RULES.values():
        for rule in rules:
            if rule["rule_key"] == rule_key:
                return rule
    return None


def _expand_operational_vertical_chip_options(badge, base_options):
    """Expand Badge-4 vertical chips per client spec."""
    from project.task_vertical import BADGE4_VERTICAL_CHIPS, badge4_vertical_chip_keys

    parent_obj = getattr(badge, "parent_object", None)
    if parent_obj is None:
        return base_options

    label_by_key = dict(BADGE4_VERTICAL_CHIPS)
    chips = []
    for vert_key in badge4_vertical_chip_keys(parent_obj):
        chips.append({
            "key": "set_vertical",
            "label": label_by_key.get(vert_key, vert_key.title()),
            "handler": "resolve_set_vertical",
            "args_schema": [
                {
                    "name": "vertical",
                    "type": "string",
                    "required": True,
                    "label": "Vertical",
                    "default": vert_key,
                    "hidden": True,
                },
            ],
        })

    for opt in base_options:
        if opt.get("key") != "set_vertical":
            chips.append(opt)
    return chips


def get_options_for_rule(rule_key: str, badge=None):
    """Return the options list for a given rule_key. Empty list if no rule
    or no options configured (e.g. legacy / manual badges).

    For audit_* rules, options are stored in ai_agents.services.audit_rules
    rather than BADGE_RULES — the audit registry is checked as a fallback.
    Pass the badge instance to allow dynamic option expansion (e.g.
    unassigned vertical chips from the assignee's vertical_map).
    """
    if badge is not None and rule_key.startswith("audit_"):
        resolution_data = badge.resolution_data or {}
        if resolution_data.get("needs_bose_decision"):
            return [
                {
                    "key": "day20_fix_myself",
                    "label": "Fix it myself",
                    "handler": "day20_fix_myself",
                    "args_schema": [],
                },
                {
                    "key": "day20_forward",
                    "label": "Forward to someone",
                    "handler": "day20_forward",
                    "args_schema": [
                        {
                            "name": "user_id",
                            "type": "integer",
                            "required": True,
                            "label": "User ID",
                        },
                    ],
                },
                {
                    "key": "day20_escalate_andy",
                    "label": "Escalate to Andy",
                    "handler": "day20_escalate_andy",
                    "args_schema": [],
                },
            ]

        if rule_key == "audit_pattern_stagnation":
            return [
                {
                    "key": "pattern_follow_up",
                    "label": "Follow up directly",
                    "handler": "pattern_follow_up",
                    "args_schema": [],
                },
                {
                    "key": "pattern_escalate_to_andy",
                    "label": "Escalate to Andy",
                    "handler": "pattern_escalate_to_andy",
                    "args_schema": [],
                },
            ]

    rule = get_rule(rule_key)
    if rule and rule.get("options"):
        options = rule["options"]
        if badge is not None and rule_key == "task_unassigned_vertical":
            return _expand_operational_vertical_chip_options(badge, options)
        return rule["options"]

    if rule_key == "weekly_time_review":
        return [
            {
                "key": "review_my_time",
                "label": "Review My Time →",
                "handler": "review_my_time",
                "args_schema": [],
            },
            DEFER_OPTION,
        ]

    if rule_key == "time_email_mismatch":
        return [
            {
                "key": "time_correct_internal",
                "label": "Time is correct — internal work",
                "handler": "mismatch_time_correct",
                "args_schema": [],
            },
            {
                "key": "wrong_project",
                "label": "Wrong project",
                "handler": "mismatch_wrong_project",
                "args_schema": [],
            },
            {
                "key": "offline_communication",
                "label": "Offline",
                "handler": "mismatch_offline",
                "args_schema": [],
            },
            {
                "key": "needs_investigation",
                "label": "Needs investigation",
                "handler": "mismatch_needs_investigation",
                "args_schema": [],
            },
        ]

    if rule_key in ("warehouse_burnout", "warehouse_no_activity"):
        return [
            {
                "key": "burnout_monitoring",
                "label": "Temporary — monitoring",
                "handler": "burnout_monitoring",
                "args_schema": [],
            },
            {
                "key": "burnout_redistributed",
                "label": "Redistributed",
                "handler": "burnout_redistributed",
                "args_schema": [],
            },
            {
                "key": "burnout_added_help",
                "label": "Added help",
                "handler": "burnout_added_help",
                "args_schema": [],
            },
            {
                "key": "burnout_adjusted_deliveries",
                "label": "Adjusted deliveries",
                "handler": "burnout_adjusted_deliveries",
                "args_schema": [],
            },
            {
                "key": "burnout_suppress_until",
                "label": "Suppress until date",
                "handler": "burnout_suppress_until",
                "args_schema": [
                    {
                        "name": "until",
                        "type": "date",
                        "required": True,
                        "label": "Suppress until",
                    },
                ],
            },
        ]

    if rule_key.startswith("audit_"):
        from ai_agents.services.audit_rules import get_audit_options_for_rule
        return get_audit_options_for_rule(rule_key, badge=badge) or []

    return []


# Object types that have at least one periodic rule. Used by the daily
# Celery sweep to avoid iterating model types with only real-time rules.
PERIODIC_OBJECT_TYPES = sorted({
    obj_type
    for obj_type, rules in BADGE_RULES.items()
    if any(r.get("timing") == "periodic" for r in rules)
})


# ---------------------------------------------------------------------------
# RULE_METADATA — agent routing + remediation hints
#
# For each rule_key, a tuple of (recommended_agent, remediation_hint):
#   recommended_agent: the supervisor's agent registry key the user (or
#                      Bravo) should hand off to so the issue gets fixed
#                      with the right tools available. Must match a key
#                      in ai_agents.agents.supervisor_agent.AGENT_REGISTRY.
#   remediation_hint:  one short sentence telling the LLM what to *try*
#                      before falling back to the multi-choice option list.
#                      Goes into both the agent tool output and the REST
#                      response so frontend tooltips can show it.
#
# Rules without an entry default to (None, None) — the agent layer falls
# back to the existing get_badge_options flow, which still works.
# ---------------------------------------------------------------------------

RULE_METADATA: dict[str, tuple[str, str]] = {
    # ---- Project (10) ----
    "prj_001": (
        "project_management",
        "Confirm which client this project belongs to and link it; ask the project owner if unsure.",
    ),
    "prj_002": (
        "task_management",
        "Use the task planner to draft tasks from the project brief, then have the PM review.",
    ),
    "co_no_start_date": (
        "project_management",
        "Set the start date — usually today if work has begun, otherwise the planned kickoff.",
    ),
    "prj_004_due_date": (
        "project_management",
        "Set either the desired due date (in-hands) or the estimated end date.",
    ),
    "co_no_in_hands_date": (
        "project_management",
        "Confirm the client's in-hands date and set desired_due_date; if unknown, use the estimated end date.",
    ),
    "prj_005": (
        "project_management",
        "All tasks are done — close the project (status=completed) or confirm there's still scope open.",
    ),
    "prj_006": (
        "project_management",
        "Project has been quiet 14+ days — check status with the assignee or pause/close it.",
    ),
    "prj_007": (
        "billing_management",
        "Generate an invoice for the uninvoiced billable time, or confirm the time isn't billable.",
    ),
    "prj_008": (
        "project_management",
        "Past due — extend the due date with client approval, or escalate to the project manager.",
    ),
    "prj_009": (
        "project_management",
        "Assign at least one staff member to the project so work can be tracked.",
    ),

    # ---- Task (14) ----
    "task_no_po": (
        "purchase_order_management",
        "Production task — link the existing PO if one exists, or have Bravo create a new PO from the task data.",
    ),
    "co_no_task": (
        "task_management",
        "Customer order has no production task — create one so production can be tracked through the pipeline.",
    ),
    "tsk_001": (
        "task_management",
        "Assign the task to whoever owns the work — usually a project assignee with the right role.",
    ),
    "tsk_002": (
        "task_management",
        "Set a realistic due date based on the project timeline and any vendor lead times.",
    ),
    "tsk_003": (
        "task_management",
        "Task is overdue — confirm a new deadline with the assignee, extend the due date, or escalate.",
    ),
    "tsk_004": (
        "task_management",
        "Billable task with no time tracked — log the hours or untick is_billable if it shouldn't be billed.",
    ),
    "tsk_005": (
        "billing_management",
        "Add this task's time to a draft invoice, or generate a new invoice for the client.",
    ),
    "tsk_006": (
        "task_management",
        "In progress for 7+ days with no updates — ping the assignee for a status check.",
    ),
    "tsk_007": (
        "task_management",
        "Link the task to a project so it shows up in the right reporting context.",
    ),
    "tsk_008": (
        "task_management",
        "Reopen the task or close the open subtasks — they need the same outcome.",
    ),
    "tsk_009": (
        "task_management",
        "Add a one-line description of what 'done' looks like; the assignee can't pick this up cold.",
    ),
    "tsk_010": (
        "purchase_order_management",
        "Production is waiting on the PO — chase the vendor or update the PO status if it's actually placed.",
    ),
    "tsk_011": (
        "task_management",
        "Attach the design/proof files Jacqueline needs for the audit trail before billing.",
    ),
    "task_no_co": (
        "purchase_order_management",
        "Link this billable task to the client order it belongs to so billing and reporting are accurate.",
    ),
    "task_no_po": (
        "purchase_order_management",
        "Create or link the vendor PO so production can be tracked against this task.",
    ),
    "xobj_001": (
        "project_management",
        "Billable hours but no client — set the project's client, or untick is_billable on the task.",
    ),

    # ---- Order (PO + CO, 18) ----
    "po_no_line_items": (
        "purchase_order_management",
        "Add line items — products, quantities, unit costs — or cancel the PO if it isn't going forward.",
    ),
    "po_001": (
        "purchase_order_management",
        "Pick the vendor for this PO; usually inferred from the linked client order's product supplier.",
    ),
    "po_003": (
        "purchase_order_management",
        "Set a real unit cost on every line item — $0 will produce wrong margins downstream.",
    ),
    "po_004": (
        "purchase_order_management",
        "Link to the originating client order via sale_order, or mark the PO as standalone with a note.",
    ),
    "po_005": (
        "purchase_order_management",
        "PO is overdue — chase the vendor for an updated ETA and update the due date, or mark as delivered.",
    ),
    "po_006": (
        "purchase_order_management",
        "Partial receipt sitting 7+ days — confirm the remainder with the vendor and check in inventory.",
    ),
    "po_007": (
        "purchase_order_management",
        "Vendor charges shipping but no shipping cost was recorded — get the actual cost and add it.",
    ),
    "po_008": (
        "purchase_order_management",
        "Pending 5+ days — chase the vendor to acknowledge / accept the PO or cancel.",
    ),
    "po_009": (
        "purchase_order_management",
        "PO is placed but has no expected delivery date — ask the vendor and set due_date.",
    ),
    "xobj_002": (
        "purchase_order_management",
        "Linked client order was cancelled — cancel this PO too or relink to a new CO.",
    ),
    "co_no_items": (
        "order_management",
        "Add the products and quantities the client ordered, or cancel the CO.",
    ),
    "co_low_confidence": (
        "order_management",
        "Review the AI-extracted fields against the source email/meeting and confirm or correct them.",
    ),
    "co_001": (
        "order_management",
        "Ask the client for their ship-to address and set it on the CO.",
    ),
    "co_003": (
        "purchase_order_management",
        "Confirmed CO has no PO — create the PO from the CO line items so vendor production can start.",
    ),
    "co_004": (
        "shipment_management",
        "Confirmed CO has no shipment — create one or note that delivery is pickup/digital.",
    ),
    "co_005": (
        "order_management",
        "CO has items but $0 total — recheck unit prices or apply pricing rules.",
    ),
    "co_006": (
        "order_management",
        "Order stale 3+ days with no fulfillment — start the PO or confirm the client still wants it.",
    ),
    "xobj_004": (
        "purchase_order_management",
        "Quote-converted CO has no PO after 3 days — kick off the vendor PO or assign a buyer.",
    ),
    "vendor_unreachable": (
        "purchase_order_management",
        "Vendor has not responded after 2+ follow-ups — escalate via phone or source an alternate vendor.",
    ),

    # ---- Bill / Invoice (8) ----
    "bill_no_co_reference": (
        "billing_management",
        "Link this invoice to its client order, or mark it as a standalone bill with a clear note.",
    ),
    "bill_outstanding_14_days": (
        "billing_management",
        "Send a payment reminder via Bravo, or note any agreed extension in the resolution.",
    ),
    "inv_001": (
        "billing_management",
        "Add the line items being billed — usually pulled from completed tasks or fulfilled CO items.",
    ),
    "inv_002": (
        "billing_management",
        "Set the client this invoice is for; usually inferred from the linked CO or project.",
    ),
    "inv_003": (
        "billing_management",
        "Invoice total is $0 — recheck line item amounts, taxes, and discounts.",
    ),
    "inv_004": (
        "billing_management",
        "Past due — send a payment reminder, log a partial payment, or escalate to admin.",
    ),
    "inv_005": (
        "billing_management",
        "Add the client's billing address so the invoice can be properly issued.",
    ),
    "inv_008": (
        "billing_management",
        "Draft sitting 14+ days — finalize and send, or cancel if no longer needed.",
    ),
    "inv_006": (
        "billing_management",
        "Invoice references a PO that's still open — confirm the PO is fulfilled before sending the invoice, or wait until receipt is logged.",
    ),
    "inv_007": (
        "billing_management",
        "Client has uninvoiced billable time across active projects — generate an invoice for the open hours.",
    ),

    # ---- Quote (10) ----
    "qt_001": (
        "proposal_management",
        "Add line items with products, quantities, and pricing rules — quote can't be sent without them.",
    ),
    "qt_002": (
        "proposal_management",
        "Quote totals to $0 with line items — recheck pricing rule application and overrides.",
    ),
    "qt_003": (
        "proposal_management",
        "Sent 7+ days with no response — send a follow-up via Bravo or call the client.",
    ),
    "qt_004": (
        "proposal_management",
        "Expiring within 5 days — follow up with the client to close before expiry.",
    ),
    "qt_005": (
        "proposal_management",
        "Quote expired — send a final follow-up, mark as lost, or extend the expiry with client agreement.",
    ),
    "qt_006": (
        "proposal_management",
        "Approved quote not yet converted — generate the client order from this quote.",
    ),
    "qt_007": (
        "proposal_management",
        "Line item category has no PricingRule — set the price manually or add a PricingRule for the category.",
    ),
    "qt_008": (
        "proposal_management",
        "Line item shows $0 cost — set blank_cost / print_cost or pick a fixed_price rule.",
    ),
    "qt_009": (
        "proposal_management",
        "Add a short client-facing message explaining the quote's scope or any caveats.",
    ),
    "qt_010": (
        "proposal_management",
        "Multiple active versions exist — close the older one (mark rejected/expired) so only the latest stands.",
    ),

    # ---- Shipment (7) ----
    "shp_001": (
        "shipment_management",
        "ShipStation shipment has no tracking — pull the tracking number from ShipStation or carrier.",
    ),
    "shp_002": (
        "shipment_management",
        "Pick the carrier (FedEx, UPS, USPS, DHL) — needed for ShipStation and the tracking message.",
    ),
    "shp_004": (
        "shipment_management",
        "Add ShipmentItems for each product going out, or cancel the shipment.",
    ),
    "shp_005": (
        "shipment_management",
        "Set the destination address — usually the client's saved ship-to or the address on the linked CO.",
    ),
    "shp_007": (
        "shipment_management",
        "Pending 3+ days — place the shipment with the carrier or cancel if no longer needed.",
    ),
    "shp_008": (
        "shipment_management",
        "Delivered but inventory wasn't decremented — record StockMovement entries for each shipped item.",
    ),
    "xobj_003": (
        "purchase_order_management",
        "Shipment delivered but PO items not received — check in PO line items so inventory matches.",
    ),

    # ---- Inventory Product (8) ----
    "product_low_stock": (
        "inventory_management",
        "Stock at/below alert threshold — ask Bravo to draft a reorder PO with the supplier.",
    ),
    "inv_p_002": (
        "inventory_management",
        "Out of stock — urgent reorder or inform clients of delays on open orders for this product.",
    ),
    "inv_p_003": (
        "inventory_management",
        "Set the supplier (Vendor FK) so reorder POs can be created automatically.",
    ),
    "inv_p_004": (
        "inventory_management",
        "Set a real unit_cost — needed for margin calculations and pricing rules.",
    ),
    "inv_p_005": (
        "inventory_management",
        "Set a category — pricing rules match by category, so blank means manual pricing only.",
    ),
    "inv_p_006": (
        "inventory_management",
        "Add a SKU for inventory tracking and external system sync.",
    ),
    "inv_p_007": (
        "inventory_management",
        "Active orders for this product but stock is 0 — rush a reorder or contact clients.",
    ),
    "inv_p_008": (
        "inventory_management",
        "Low-stock alert set but no supplier — assign a vendor so reorders can be automated.",
    ),

    # ---- Vendor (3) ----
    "vnd_001": (
        "purchase_order_management",
        "Set lead_time_days from past PO history or ask the vendor — needed for due-date estimates.",
    ),
    "vnd_002": (
        "purchase_order_management",
        "Configure VendorService entries with pricing so this vendor can be picked on quotes/POs.",
    ),
    "vnd_003": (
        "purchase_order_management",
        "Vendor has 30+ day stale POs — review and chase, cancel, or close them out.",
    ),

    # ---- Client (3) ----
    "clt_001": (
        "client_management",
        "Ask the client for their primary address and add it to the ClientProfile.",
    ),
    "clt_002": (
        "billing_management",
        "Outstanding 30+ days — send a final reminder, escalate to admin, or arrange a payment plan.",
    ),
    "clt_003": (
        "client_management",
        "Active projects but no activity 30+ days — reach out to confirm scope is still active or pause.",
    ),

    # ---- Internal (kept) ----
    "proposal_aging_7d": (
        "proposal_management",
        "Send a check-in to the client about the proposal — light-touch follow-up.",
    ),
    "proposal_aging_14d": (
        "proposal_management",
        "14 days, no response — send a clearer follow-up or mark as lost if signals are negative.",
    ),
    "proposal_aging_21d": (
        "proposal_management",
        "21 days — send a final follow-up, mark lost, or archive to keep the pipeline clean.",
    ),
    "onboarding_incomplete": (
        "client_team_onboarding",
        "Walk the client (or PM) through the open onboarding steps so the account is fully set up.",
    ),

    # ---- Email routing badges ----
    "email_unrouted": (
        "email_management",
        "Route this email to the correct project or dismiss it.",
    ),
    "email_digest_failed": (
        "email_management",
        "Retry AI processing for this email or review manually.",
    ),

    # ---- Housekeeping spec new badges ----

    # F4
    "f4_task_no_shipment_billing": (
        "billing_management",
        "Attach the billing record or note that this task is non-billable so accounting can close the loop.",
    ),

    # P1 — Stale Opportunity
    "p1_stale_opp_14d": (
        "project_management",
        "Opportunity open 14 days — confirm it's still active or move it forward.",
    ),
    "p1_stale_opp_30d": (
        "project_management",
        "30 days with no decision — send a follow-up or close the opportunity with a reason.",
    ),
    "p1_stale_opp_45d": (
        "project_management",
        "45 days — convert to project, declare dead, or archive to keep the pipeline clean.",
    ),

    # P3 — Vague name
    "p3_vague_project_name": (
        "project_management",
        "Rename with a time period or deliverable type so the team can identify it at a glance.",
    ),
    "p3_vague_task_name": (
        "task_management",
        "Rename with enough specificity that the assignee can pick it up cold without asking.",
    ),
    "task_unassigned_vertical": (
        "task_management",
        "Pick the correct vertical chip (Design, Production, Social, Architecture, or Photography).",
    ),
    "weekly_time_review": (
        "task_management",
        "Open your time tracker and confirm this week's entries before Friday billing.",
    ),
    "time_email_mismatch": (
        "task_management",
        "Verify logged hours against client communications or pick a resolution chip.",
    ),
    "warehouse_burnout": (
        "task_management",
        "Review warehouse workload and redistribute or add help if needed.",
    ),
    "warehouse_no_activity": (
        "task_management",
        "Check in with the warehouse worker — zero completions for multiple days.",
    ),

    # S1 — Content Overdue
    "s1_content_overdue": (
        "project_management",
        "Post the content or reschedule; cancel only if it's no longer relevant.",
    ),

    # S2 — Client no response to ideation
    "s2_concept_no_response": (
        "project_management",
        "Send a gentle follow-up to the client or extend the review deadline.",
    ),

    # S3 — Shoot checklist incomplete
    "s3_checklist_48h": (
        "task_management",
        "Review checklist and complete outstanding items before the shoot.",
    ),
    "s3_checklist_24h": (
        "task_management",
        "Final check — complete all remaining checklist items or postpone the shoot.",
    ),

    # CT1 — Handoff Stall
    "ct1_handoff_stall": (
        "billing_management",
        "Confirm with the team whether this is a billing milestone and whether the next phase should kick off.",
    ),
}


def get_rule_metadata(rule_key: str) -> dict:
    """Return ``{recommended_agent, remediation_hint}`` for a rule_key.

    Falls back to ``{None, None}`` for unknown / manual badges so the
    agent layer can still proceed via the existing options flow.
    """
    agent, hint = RULE_METADATA.get(rule_key, (None, None))
    return {"recommended_agent": agent, "remediation_hint": hint}


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class BadgeRulesEngine:
    """Evaluates badge rules against objects and creates/resolves badges."""

    def evaluate_object(self, obj, timing: str = "all"):
        """
        Check rules for this object type, create badges for failures,
        auto-resolve badges where condition is now met.

        timing:
          "all" (default) — evaluate every rule for this object type
          "real-time"     — only rules with timing="real-time" (signals)
          "periodic"      — only rules with timing="periodic" (Celery sweep)

        Returns: tuple of (created_badges, resolved_badges)

        Isolation contract: this method MUST NOT raise. Any rule that errors
        is logged and skipped.
        """
        try:
            return self._evaluate_object_inner(obj, timing=timing)
        except Exception:
            logger.exception(
                "Badge engine top-level failure for %s pk=%s — swallowed to "
                "protect caller",
                getattr(obj, "_meta", None) and obj._meta.label,
                getattr(obj, "pk", None),
            )
            return [], []

    def _evaluate_object_inner(self, obj, timing: str):
        from ai_agents.models import Badge  # noqa: F401  (used by sub-method)

        obj_type = obj._meta.model_name
        rules = BADGE_RULES.get(obj_type, [])
        if not rules:
            return [], []

        disabled = _disabled_rule_keys()
        ct = ContentType.objects.get_for_model(obj)
        created = []
        resolved = []

        for rule in rules:
            rule_key = rule["rule_key"]
            if rule_key in disabled:
                logger.debug("Badge rule %s skipped (disabled via settings)", rule_key)
                continue
            if timing != "all":
                rule_timing = rule.get("timing", "real-time")
                if rule_timing != timing:
                    continue

            try:
                self._evaluate_one_rule(obj, ct, rule, created, resolved)
            except Exception:
                logger.exception(
                    "Badge rule %s raised for %s pk=%s — skipping",
                    rule_key,
                    obj_type,
                    obj.pk,
                )

        return created, resolved

    def _evaluate_one_rule(self, obj, ct, rule, created, resolved):
        """Evaluate a single rule. May raise; the caller catches per-rule."""
        from ai_agents.models import Badge

        rule_key = rule["rule_key"]
        obj_type = obj._meta.model_name

        condition_failed = rule["check"](obj)

        existing = Badge.objects.filter(
            content_type=ct,
            object_id=obj.pk,
            rule_key=rule_key,
            resolved_at__isnull=True,
        ).first()

        if condition_failed and not existing and is_manually_dismissed(rule_key, ct, obj.pk):
            return

        if condition_failed and not existing:
            routed_users = self._resolve_routed_users(rule["owner_role"], obj)
            if not routed_users:
                logger.warning(
                    "No routed users found for badge rule %s (role=%s), skipping",
                    rule_key,
                    rule["owner_role"],
                )
                return
            owner = routed_users[0]
            with transaction.atomic():
                if not Badge.objects.filter(
                    content_type=ct,
                    object_id=obj.pk,
                    rule_key=rule_key,
                    resolved_at__isnull=True,
                ).exists():
                    badge = Badge(
                        badge_type=rule["badge_type"],
                        content_type=ct,
                        object_id=obj.pk,
                        description=rule["description_fn"](obj) if callable(rule.get("description_fn")) else rule["description"],
                        rule_key=rule_key,
                        owner=owner,
                    )
                    badge.save()
                    badge.routed_to.set(routed_users)
                    created.append(badge)
                    if len(routed_users) > 1:
                        extra = ", ".join(str(u) for u in routed_users[1:])
                        logger.info(
                            "Badge created: [%s] %s on %s pk=%s → owner=%s + routed_to=[%s]",
                            rule["badge_type"], rule_key, obj_type, obj.pk, owner, extra,
                        )
                    else:
                        logger.info(
                            "Badge created: [%s] %s on %s pk=%s → owner=%s",
                            rule["badge_type"], rule_key, obj_type, obj.pk, owner,
                        )

        elif not condition_failed and existing:
            existing.resolve(method="auto", note="Condition met automatically")
            resolved.append(existing)
            logger.info(
                "Badge auto-resolved: %s on %s pk=%s",
                rule_key,
                obj_type,
                obj.pk,
            )

        elif condition_failed and existing:
            # Refresh routed_to in case the rule's owner_role spec was
            # broadened (e.g. single → multi-user). Adds new users without
            # disturbing the badge's existing identity / created_at.
            current_routed = self._resolve_routed_users(rule["owner_role"], obj)
            if current_routed:
                existing_ids = set(existing.routed_to.values_list("id", flat=True))
                new_users = [u for u in current_routed if u.id not in existing_ids]
                if new_users:
                    existing.routed_to.add(*new_users)
                    logger.info(
                        "Badge %s on %s pk=%s — added routed_to: %s",
                        rule_key, obj_type, obj.pk,
                        [u.email for u in new_users],
                    )

    def _resolve_routed_users(self, role_spec, obj):
        """Map a single role string OR a list of role strings → ordered list
        of unique Users for routing.

        Backward-compat: a string (e.g. ``"production_manager"``) is treated
        as ``[role]``. The first user in the returned list becomes the
        primary ``owner``; the rest go into the ``routed_to`` M2M.

        For each role key the resolver returns *all* matching active users
        — so a rule routed to ``"owner"`` reaches every Owner user, not just
        the first one. Matches the spec's "Routes to: Jana, Jacqueline"
        intent when multiple owners exist.

        Special key ``"assignee"`` resolves to the related project / task
        assignees rather than a UserRoleChoices row, so spec entries like
        "Routes to: Assignee, Jana" can be encoded as
        ``["assignee", "production_manager"]``.
        """
        if isinstance(role_spec, str):
            role_keys = [role_spec]
        else:
            role_keys = [r for r in role_spec if r]

        seen_ids = set()
        ordered = []
        for key in role_keys:
            if key == "assignee":
                candidates = self._resolve_assignees(obj)
            else:
                candidates = self._resolve_owners_for_role(key, obj)
            for u in candidates:
                if u.id not in seen_ids:
                    seen_ids.add(u.id)
                    ordered.append(u)
        # Last-resort fallback so a badge is never silently dropped.
        if not ordered:
            single = self._resolve_owner(role_keys[0] if role_keys else "", obj)
            if single:
                ordered.append(single)
        return ordered

    def _resolve_owners_for_role(self, role_key, obj):
        """Return *all* active users for a role key, prioritising assignees
        of the related project so badges go to the people closest to the work."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        target_role = OWNER_ROLE_MAP.get(role_key)
        if target_role is None:
            return []

        # Prefer project assignees with the matching role first
        users = []
        seen = set()
        project = self._get_related_project(obj)
        if project:
            for a in project.assignees.filter(role=target_role, is_active=True):
                if a.id not in seen:
                    seen.add(a.id)
                    users.append(a)

        # Then any active user with that role (sorted for deterministic order)
        for u in User.objects.filter(role=target_role, is_active=True).order_by("id"):
            if u.id not in seen:
                seen.add(u.id)
                users.append(u)
        return users

    def _resolve_assignees(self, obj):
        """Resolve the "Assignee" route key.

        - For Task: ``task.assignee``
        - For Project: every active user in ``project.assignees``
        - For anything with a ``project`` FK: that project's assignees
        - Returns at most a small list; never raises."""
        from project.models import Project

        try:
            from project.models.task import Task
        except Exception:
            Task = None

        if Task is not None and isinstance(obj, Task):
            return [obj.assignee] if obj.assignee_id and obj.assignee.is_active else []

        if isinstance(obj, Project):
            return list(obj.assignees.filter(is_active=True))

        related_project = getattr(obj, "project", None)
        if related_project is not None:
            return list(related_project.assignees.filter(is_active=True))
        return []

    def _resolve_owner(self, role_key, obj):
        """
        Map role key to an actual User.

        Strategy:
        1. If the object has a project with assignees, prefer assignees with matching role
        2. Fall back to any active user with that exact role
        3. Fall back through a role chain (super_admin → owner → admin → any active staff)
           so badges are never lost due to missing staff with a specific role.
        """
        from django.contrib.auth import get_user_model

        User = get_user_model()
        target_role = OWNER_ROLE_MAP.get(role_key)
        if target_role is None:
            return None

        # 1. Try from project assignees first
        project = self._get_related_project(obj)
        if project:
            assignee = project.assignees.filter(
                role=target_role,
                is_active=True,
            ).first()
            if assignee:
                return assignee

        # 2. Any active user with that exact role
        user = User.objects.filter(role=target_role, is_active=True).first()
        if user:
            return user

        # 3. Fallback chain (handles small teams missing specific roles)
        fallback_roles = [
            UserRoleChoices.SUPER_ADMIN,
            UserRoleChoices.OWNER,
            UserRoleChoices.ADMIN,
            UserRoleChoices.PROJECT_MANAGER,
            UserRoleChoices.PRODUCTION_LEAD,
        ]
        return (
            User.objects.filter(role__in=fallback_roles, is_active=True)
            .order_by("role")
            .first()
        )

    def _get_related_project(self, obj):
        """Get the related Project from any object type."""
        from project.models import Project

        if isinstance(obj, Project):
            return obj
        # Task, Bill, etc. may have a project FK
        return getattr(obj, "project", None)

    # ----- Blocking-badge gates --------------------------------------------
    # NOTE: these are intentionally TEMP-killed. Critical/blocking badges
    # are created as alerts but they MUST NOT prevent stage transitions or
    # any other workflow today. Removing the two early-return lines below
    # flips the system back to enforcing.

    def has_blocking_badges(self, obj):
        """Check if object has any unresolved Blocking badges."""
        # TEMP KILL SWITCH: badge enforcement disabled. Remove this line to restore.
        return False

        from ai_agents.models import Badge

        ct = ContentType.objects.get_for_model(obj)
        return Badge.objects.filter(
            content_type=ct,
            object_id=obj.pk,
            badge_type="blocking",
            resolved_at__isnull=True,
        ).exists()

    def can_advance_stage(self, obj):
        """Check if stage transition is allowed (no blocking badges)."""
        return not self.has_blocking_badges(obj)

    def get_blocking_badges(self, obj):
        """Return all unresolved blocking badges for an object."""
        # TEMP KILL SWITCH: badge enforcement disabled. Remove this line to restore.
        return []

        from ai_agents.models import Badge

        ct = ContentType.objects.get_for_model(obj)
        return list(
            Badge.objects.filter(
                content_type=ct,
                object_id=obj.pk,
                badge_type="blocking",
                resolved_at__isnull=True,
            )
        )


# ---------------------------------------------------------------------------
# Startup schema guard
# ---------------------------------------------------------------------------


_RULE_KEY_TO_MODEL = {
    "project": "project.Project",
    "task": "project.Task",
    "order": ("client.Order", "purchase_order.Order"),
    "bill": "billing.Bill",
    "product": "inventory.Product",
    "quote": "quoting.Quote",
    "vendor": "purchase_order.Vendor",
    "shipment": "client.Shipment",
    "clientprofile": "client.ClientProfile",
    "projectproposal": "project.ProjectProposal",
    "onboardingchecklist": "client.OnboardingChecklist",
    # Housekeeping spec additions
    "opportunity": "project.Opportunity",
    "contentitem": "social.ContentItem",
    "conceptbatch": "social.ConceptBatch",
    "shoot": "social.Shoot",
    "gmailemail": "integration.GmailEmail",
}


def validate_rules_schema():
    """Best-effort startup check that every rule's target model loads.

    Warn-only by design: a single broken rule must never prevent Django from
    booting. Returns a list of warning strings (empty when healthy).
    """
    from django.apps import apps

    warnings = []
    for obj_type in BADGE_RULES.keys():
        target = _RULE_KEY_TO_MODEL.get(obj_type)
        if target is None:
            warnings.append(
                f"badge_rules: no model mapping for rule group '{obj_type}'"
            )
            continue
        targets = target if isinstance(target, tuple) else (target,)
        for dotted in targets:
            app_label, model_name = dotted.split(".")
            try:
                apps.get_model(app_label, model_name)
            except LookupError:
                warnings.append(
                    f"badge_rules: model '{dotted}' for rule group "
                    f"'{obj_type}' not found — rules in this group will "
                    f"never fire"
                )
    for w in warnings:
        logger.warning(w)
    return warnings
