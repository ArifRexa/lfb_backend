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


# ---------------------------------------------------------------------------
# Handlers — Order (CO/PO) lifecycle
# ---------------------------------------------------------------------------


def cancel_order(badge, args):
    """Cancel either a Client Order or a Purchase Order via its status."""
    order = badge.parent_object
    order.status = "cancelled"
    order.save(update_fields=["status", "updated_at"])
    return {"action": "cancel_order", "order_id": order.pk, "type": order._meta.label}


def open_in_editor(badge, args):
    """No backend mutation — UI-only marker that the user has opened the
    record to fix it manually. Resolving the badge here would be premature
    (the data gap still exists). Instead, we leave the badge open and just
    log an acknowledgement so the user is bounced into the editor."""
    return {
        "action": "open_in_editor",
        "object_type": badge.content_type.model,
        "object_id": badge.object_id,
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


def snooze_badge(badge, args):
    """Same effect as defer for now — the next post_save / nightly scan
    will recreate the badge if still applicable. Logged with a date hint
    so a future snooze-aware engine can honour it."""
    days = int(args.get("days", 7))
    until = timezone.now() + timedelta(days=days)
    return {"action": "snooze_badge", "days": days, "until": until.isoformat()}


def request_via_bravo(badge, args):
    """Stub: the user asked Bravo to handle this. v1 just resolves with a
    queued note — a follow-up PR will dispatch the matching agent workflow
    via the orchestrator. The badge resolves now so it leaves the user's
    inbox; if Bravo's later attempt fails, a new badge will fire."""
    return {
        "action": "request_via_bravo",
        "rule_key": badge.rule_key,
        "status": "queued",
        "_TODO": "wire to ai_agents.orchestrator.engine for the matching workflow",
    }


# ---------------------------------------------------------------------------
# Registry + dispatcher
# ---------------------------------------------------------------------------


HANDLERS = {
    "set_in_hands_date": set_in_hands_date,
    "use_estimated_end_date": use_estimated_end_date,
    "set_start_date": set_start_date,
    "set_start_date_today": set_start_date_today,
    "link_existing_po": link_existing_po,
    "link_existing_co": link_existing_co,
    "link_bill_to_co": link_bill_to_co,
    "cancel_order": cancel_order,
    "open_in_editor": open_in_editor,
    "mark_reviewed": mark_reviewed,
    "mark_proposal_lost": mark_proposal_lost,
    "archive_proposal": archive_proposal,
    "defer_badge": defer_badge,
    "snooze_badge": snooze_badge,
    "request_via_bravo": request_via_bravo,
}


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

    options = get_options_for_rule(badge.rule_key)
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
                )
        return True, result, ""
    except Exception as exc:
        logger.exception(
            "Badge action failed: badge=%s option=%s rule=%s",
            badge.pk, option_key, badge.rule_key,
        )
        return False, None, f"Action failed: {exc}"
