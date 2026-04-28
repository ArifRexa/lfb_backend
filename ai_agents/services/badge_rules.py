"""
Badge Creation Rules Engine.

Evaluates configurable rules against objects and creates/resolves badges.
Rules are defined per object type (project, task, order, bill).

Owner routing maps role keys to UserRoleChoices values:
  - "owner" → OWNER (Michael)
  - "production_manager" → PRODUCTION_LEAD (Jana)
  - "project_manager" → PROJECT_MANAGER
  - "admin" → ADMIN (Jacqueline / finance)
"""

import logging

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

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
}


def _is_po(obj):
    """Check if obj is a purchase_order.Order (not client.Order)."""
    return obj._meta.app_label == "purchase_order"


def _is_co(obj):
    """Check if obj is a client.Order (not purchase_order.Order)."""
    return obj._meta.app_label == "client"


# ---------------------------------------------------------------------------
# Badge rules — configurable per model type
# Each rule:
#   rule_key:    unique machine key (used to prevent duplicates)
#   badge_type:  "blocking" | "warning" | "info" | "bravo"
#   description: human-readable text shown to the badge owner
#   check:       callable(obj) → True if something is WRONG (badge needed)
#   owner_role:  key into OWNER_ROLE_MAP for who owns this badge
# ---------------------------------------------------------------------------

# Each rule may carry an "options" list — the multiple-choice resolutions
# the human can pick on the badge UI ("interactive badges"). Each option:
#   key:         stable machine key for dispatcher
#   label:       button text shown to the user
#   handler:     name registered in ai_agents.services.badge_actions.HANDLERS
#   args_schema: list of {name, type, required, label} the frontend renders
#                as form inputs (empty list = no extra args needed)
#
# Adding new options is purely additive: read at API time, no migration.

DEFER_OPTION = {
    "key": "defer_for_review",
    "label": "Flag for review later",
    "handler": "defer_badge",
    "args_schema": [
        {
            "name": "reason",
            "type": "string",
            "required": False,
            "label": "Reason (optional)",
        },
    ],
}

BADGE_RULES = {
    "project": [
        {
            "rule_key": "co_no_in_hands_date",
            "badge_type": "blocking",
            "description": "In-hands date not set — cannot plan production timeline",
            "check": lambda obj: (
                obj.desired_due_date is None and obj.est_end_date is None
            ),
            "owner_role": "owner",
            "options": [
                {
                    "key": "set_in_hands_date",
                    "label": "Set the in-hands date now",
                    "handler": "set_in_hands_date",
                    "args_schema": [
                        {
                            "name": "date",
                            "type": "date",
                            "required": True,
                            "label": "In-hands date",
                        },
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
            "badge_type": "warning",
            "description": "Project start date not set",
            "check": lambda obj: obj.start_date is None,
            "owner_role": "project_manager",
            "options": [
                {
                    "key": "set_start_date",
                    "label": "Set the start date now",
                    "handler": "set_start_date",
                    "args_schema": [
                        {
                            "name": "date",
                            "type": "date",
                            "required": True,
                            "label": "Start date",
                        },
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
    ],
    "task": [
        {
            "rule_key": "task_no_po",
            "badge_type": "blocking",
            "description": "No purchase order linked — cannot track vendor production",
            "check": lambda obj: obj.purchase_order_id is None,
            "owner_role": "production_manager",
            "options": [
                {
                    "key": "link_existing_po",
                    "label": "Link to an existing PO",
                    "handler": "link_existing_po",
                    "args_schema": [
                        {
                            "name": "po_id",
                            "type": "integer",
                            "required": True,
                            "label": "Purchase Order ID",
                        },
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
            "badge_type": "warning",
            "description": "No client order linked to this task",
            "check": lambda obj: obj.customer_order_id is None,
            "owner_role": "production_manager",
            "options": [
                {
                    "key": "link_existing_co",
                    "label": "Link to an existing CO",
                    "handler": "link_existing_co",
                    "args_schema": [
                        {
                            "name": "co_id",
                            "type": "integer",
                            "required": True,
                            "label": "Client Order ID",
                        },
                    ],
                },
                {
                    "key": "create_co_via_bravo",
                    "label": "Ask Bravo to create a new CO",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
    ],
    "order": [
        # --- Purchase Order rules (purchase_order app) ---
        {
            "rule_key": "po_no_line_items",
            "badge_type": "blocking",
            "description": "Purchase order has no line items",
            "check": lambda obj: _is_po(obj) and not obj.items.exists(),
            "owner_role": "production_manager",
            "options": [
                {
                    "key": "open_in_editor",
                    "label": "Open the PO to add items",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                {
                    "key": "cancel_po",
                    "label": "Cancel this PO",
                    "handler": "cancel_order",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
        # --- Client Order (CO) rules (client app) ---
        {
            "rule_key": "co_no_items",
            "badge_type": "blocking",
            "description": "Client order has no line items — add products before activating",
            "check": lambda obj: _is_co(obj) and not obj.items.exists(),
            "owner_role": "owner",
            "options": [
                {
                    "key": "open_in_editor",
                    "label": "Open the CO to add items",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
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
            "badge_type": "warning",
            "description": "AI extraction confidence is low — review required",
            "check": lambda obj: (
                _is_co(obj)
                and (obj.ai_processing_notes or {}).get("confidence") == "low"
            ),
            "owner_role": "owner",
            "options": [
                {
                    "key": "confirm_extraction",
                    "label": "I have reviewed — extraction looks correct",
                    "handler": "mark_reviewed",
                    "args_schema": [],
                },
                {
                    "key": "open_in_editor",
                    "label": "Open the CO to fix the data",
                    "handler": "open_in_editor",
                    "args_schema": [],
                },
                DEFER_OPTION,
            ],
        },
    ],
    "bill": [
        {
            "rule_key": "bill_no_co_reference",
            "badge_type": "blocking",
            "description": "Invoice has no client order reference",
            "check": lambda obj: obj.order_id is None,
            "owner_role": "admin",
            "options": [
                {
                    "key": "link_existing_co",
                    "label": "Link to an existing CO",
                    "handler": "link_bill_to_co",
                    "args_schema": [
                        {
                            "name": "co_id",
                            "type": "integer",
                            "required": True,
                            "label": "Client Order ID",
                        },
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
            "badge_type": "warning",
            "description": "Invoice outstanding for 14+ days",
            "check": lambda obj: _is_invoice_outstanding(obj),
            "owner_role": "admin",
            "options": [
                {
                    "key": "send_reminder",
                    "label": "Send a reminder via Bravo",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "snooze_7d",
                    "label": "Snooze for 7 days",
                    "handler": "snooze_badge",
                    "args_schema": [
                        {
                            "name": "days",
                            "type": "integer",
                            "required": False,
                            "label": "Days to snooze",
                            "default": 7,
                        },
                    ],
                },
                DEFER_OPTION,
            ],
        },
    ],
    "product": [
        {
            "rule_key": "product_low_stock",
            "badge_type": "warning",
            "description": "Stock below reorder threshold — consider reordering",
            "check": lambda obj: _is_product_low_stock(obj),
            "owner_role": "warehouse",
            "options": [
                {
                    "key": "create_reorder_po",
                    "label": "Ask Bravo to create a reorder PO",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "snooze_7d",
                    "label": "Snooze for 7 days",
                    "handler": "snooze_badge",
                    "args_schema": [
                        {
                            "name": "days",
                            "type": "integer",
                            "required": False,
                            "label": "Days to snooze",
                            "default": 7,
                        },
                    ],
                },
                DEFER_OPTION,
            ],
        },
    ],
    "projectproposal": [
        {
            "rule_key": "proposal_aging_7d",
            "badge_type": "info",
            "description": "Proposal sent 7+ days ago with no response — consider a check-in",
            "check": lambda obj: _proposal_age_days(obj) >= 7,
            "owner_role": "owner",
            "options": [
                {
                    "key": "send_followup",
                    "label": "Ask Bravo to send a follow-up",
                    "handler": "request_via_bravo",
                    "args_schema": [],
                },
                {
                    "key": "snooze_7d",
                    "label": "Snooze for 7 days",
                    "handler": "snooze_badge",
                    "args_schema": [
                        {
                            "name": "days",
                            "type": "integer",
                            "required": False,
                            "label": "Days",
                            "default": 7,
                        },
                    ],
                },
                DEFER_OPTION,
            ],
        },
        {
            "rule_key": "proposal_aging_14d",
            "badge_type": "warning",
            "description": "Proposal sent 14+ days ago with no response — follow up",
            "check": lambda obj: _proposal_age_days(obj) >= 14,
            "owner_role": "owner",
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
            "badge_type": "blocking",
            "description": "Proposal sent 21+ days ago with no response — follow up or archive",
            "check": lambda obj: _proposal_age_days(obj) >= 21,
            "owner_role": "owner",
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
    "onboardingchecklist": [
        {
            "rule_key": "onboarding_incomplete",
            "badge_type": "info",
            "description": "Client onboarding has open steps — collect what's missing so they're fully set up.",
            "check": lambda obj: not obj.is_complete and bool(obj.pending_steps()),
            "owner_role": "project_manager",
            "options": [DEFER_OPTION],
        },
    ],
}


def get_rule(rule_key: str):
    """Return the rule dict for a given rule_key, or None if not found."""
    for rules in BADGE_RULES.values():
        for rule in rules:
            if rule["rule_key"] == rule_key:
                return rule
    return None


def get_options_for_rule(rule_key: str):
    """Return the options list for a given rule_key. Empty list if no rule
    or no options configured (e.g. legacy / manual badges)."""
    rule = get_rule(rule_key)
    if not rule:
        return []
    return rule.get("options", []) or []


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


def _is_invoice_outstanding(bill):
    """Check if a bill/invoice is overdue by 14+ days."""
    from django.utils import timezone

    if bill.status in ("paid", "cancelled", "deposited"):
        return False
    if bill.due_date is None:
        return False
    return (timezone.now().date() - bill.due_date).days >= 14


def _proposal_age_days(proposal) -> int:
    """Days since the proposal was last sent/re-sent/followed-up, while it's
    still awaiting a response. Returns 0 for terminal or pre-send statuses so
    the badge check short-circuits.
    """
    from django.utils import timezone

    # Statuses where aging matters (client owes us a response).
    open_statuses = {"sent", "re_sent", "pending", "review", "revision_requested"}
    if proposal.status not in open_statuses:
        return 0

    # The clock resets on each follow-up.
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


class BadgeRulesEngine:
    """Evaluates badge rules against objects and creates/resolves badges."""

    def evaluate_object(self, obj):
        """
        Check all rules for this object type, create badges for failures,
        auto-resolve badges where condition is now met.

        Returns: tuple of (created_badges, resolved_badges)

        Isolation contract: this method MUST NOT raise. Any rule that errors
        is logged and skipped — the caller (signal handler / Celery task)
        depends on this so that a buggy rule can never break a user-facing
        action like creating a project or saving a task.
        """
        try:
            return self._evaluate_object_inner(obj)
        except Exception:
            logger.exception(
                "Badge engine top-level failure for %s pk=%s — swallowed to "
                "protect caller",
                getattr(obj, "_meta", None) and obj._meta.label,
                getattr(obj, "pk", None),
            )
            return [], []

    def _evaluate_object_inner(self, obj):
        from ai_agents.models import Badge

        obj_type = obj._meta.model_name  # "project", "task", "order", "bill"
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

            try:
                self._evaluate_one_rule(obj, ct, rule, created, resolved)
            except Exception:
                # Per-rule isolation: a bad rule never poisons sibling rules
                # or the caller's transaction. The savepoint inside
                # _evaluate_one_rule rolls back on its own.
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

        if condition_failed and not existing:
            owner = self._resolve_owner(rule["owner_role"], obj)
            if owner is None:
                logger.warning(
                    "No owner found for badge rule %s (role=%s), skipping",
                    rule_key,
                    rule["owner_role"],
                )
                return
            # Savepoint: if badge.save() raises (validation, IntegrityError,
            # etc.) the savepoint rolls back cleanly without breaking the
            # outer transaction. The exception then bubbles up to the
            # per-rule try/except in _evaluate_object_inner.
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
                        description=rule["description"],
                        rule_key=rule_key,
                        owner=owner,
                    )
                    badge.save()
                    created.append(badge)
                    logger.info(
                        "Badge created: [%s] %s on %s pk=%s → owner=%s",
                        rule["badge_type"],
                        rule_key,
                        obj_type,
                        obj.pk,
                        owner,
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

        # 3. Fallback chain (handles small teams missing specific roles like admin)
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
# Maps the rule-table key (Model._meta.model_name lowercased) to the dotted
# Django model path. Used by validate_rules_schema() to refuse running with
# a rule that references a model that no longer exists.
_RULE_KEY_TO_MODEL = {
    "project": "project.Project",
    "task": "project.Task",
    "order": ("client.Order", "purchase_order.Order"),  # both share rules
    "bill": "billing.Bill",
    "product": "inventory.Product",
    "projectproposal": "project.ProjectProposal",
    "onboardingchecklist": "client.OnboardingChecklist",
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
