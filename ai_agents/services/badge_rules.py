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

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)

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
        },
        {
            "rule_key": "co_no_start_date",
            "badge_type": "warning",
            "description": "Project start date not set",
            "check": lambda obj: obj.start_date is None,
            "owner_role": "project_manager",
        },
    ],
    "task": [
        {
            "rule_key": "task_no_po",
            "badge_type": "blocking",
            "description": "No purchase order linked — cannot track vendor production",
            "check": lambda obj: obj.purchase_order_id is None,
            "owner_role": "production_manager",
        },
        {
            "rule_key": "task_no_co",
            "badge_type": "warning",
            "description": "No client order linked to this task",
            "check": lambda obj: obj.customer_order_id is None,
            "owner_role": "production_manager",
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
        },
        # --- Client Order (CO) rules (client app) ---
        {
            "rule_key": "co_no_items",
            "badge_type": "blocking",
            "description": "Client order has no line items — add products before activating",
            "check": lambda obj: _is_co(obj) and not obj.items.exists(),
            "owner_role": "owner",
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
        },
    ],
    "bill": [
        {
            "rule_key": "bill_no_co_reference",
            "badge_type": "blocking",
            "description": "Invoice has no client order reference",
            "check": lambda obj: obj.order_id is None,
            "owner_role": "admin",
        },
        {
            "rule_key": "bill_outstanding_14_days",
            "badge_type": "warning",
            "description": "Invoice outstanding for 14+ days",
            "check": lambda obj: _is_invoice_outstanding(obj),
            "owner_role": "admin",
        },
    ],
    "product": [
        {
            "rule_key": "product_low_stock",
            "badge_type": "warning",
            "description": "Stock below reorder threshold — consider reordering",
            "check": lambda obj: _is_product_low_stock(obj),
            "owner_role": "warehouse",
        },
    ],
    "projectproposal": [
        {
            "rule_key": "proposal_aging_7d",
            "badge_type": "info",
            "description": "Proposal sent 7+ days ago with no response — consider a check-in",
            "check": lambda obj: _proposal_age_days(obj) >= 7,
            "owner_role": "owner",
        },
        {
            "rule_key": "proposal_aging_14d",
            "badge_type": "warning",
            "description": "Proposal sent 14+ days ago with no response — follow up",
            "check": lambda obj: _proposal_age_days(obj) >= 14,
            "owner_role": "owner",
        },
        {
            "rule_key": "proposal_aging_21d",
            "badge_type": "blocking",
            "description": "Proposal sent 21+ days ago with no response — follow up or archive",
            "check": lambda obj: _proposal_age_days(obj) >= 21,
            "owner_role": "owner",
        },
    ],
}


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
        """
        from ai_agents.models import Badge

        obj_type = obj._meta.model_name  # "project", "task", "order", "bill"
        rules = BADGE_RULES.get(obj_type, [])
        if not rules:
            return [], []

        ct = ContentType.objects.get_for_model(obj)
        created = []
        resolved = []

        for rule in rules:
            try:
                condition_failed = rule["check"](obj)
            except Exception:
                logger.exception(
                    "Badge rule %s check failed for %s pk=%s",
                    rule["rule_key"],
                    obj_type,
                    obj.pk,
                )
                continue

            existing = Badge.objects.filter(
                content_type=ct,
                object_id=obj.pk,
                rule_key=rule["rule_key"],
                resolved_at__isnull=True,
            ).first()

            if condition_failed and not existing:
                # Create new badge
                owner = self._resolve_owner(rule["owner_role"], obj)
                if owner is None:
                    logger.warning(
                        "No owner found for badge rule %s (role=%s), skipping",
                        rule["rule_key"],
                        rule["owner_role"],
                    )
                    continue
                with transaction.atomic():
                    # Double-check to prevent race condition
                    if not Badge.objects.filter(
                        content_type=ct,
                        object_id=obj.pk,
                        rule_key=rule["rule_key"],
                        resolved_at__isnull=True,
                    ).exists():
                        badge = Badge(
                            badge_type=rule["badge_type"],
                            content_type=ct,
                            object_id=obj.pk,
                            description=rule["description"],
                            rule_key=rule["rule_key"],
                            owner=owner,
                        )
                        badge.save()
                        created.append(badge)
                        logger.info(
                            "Badge created: [%s] %s on %s pk=%s → owner=%s",
                            rule["badge_type"],
                            rule["rule_key"],
                            obj_type,
                            obj.pk,
                            owner,
                        )

            elif not condition_failed and existing:
                # Auto-resolve
                existing.resolve(method="auto", note="Condition met automatically")
                resolved.append(existing)
                logger.info(
                    "Badge auto-resolved: %s on %s pk=%s",
                    rule["rule_key"],
                    obj_type,
                    obj.pk,
                )

        return created, resolved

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
