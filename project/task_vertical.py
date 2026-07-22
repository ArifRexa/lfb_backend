"""Task vertical classification shared by TaskFilterSet and audit rules."""

from __future__ import annotations

from user.constants import UserRoleChoices

VERTICAL_FILTER_CHOICES = (
    ("unassigned", "Unassigned"),
    ("design", "Design"),
    ("production", "Production"),
    ("social", "Social"),
    ("architecture", "Architecture"),
    ("photography", "Photography"),
    ("warehouse", "Warehouse"),
    ("other", "Other"),
)

# Badge-4 / PROD-17 inline chip options (client spec).
BADGE4_VERTICAL_CHIPS = (
    ("design", "Design"),
    ("production", "Production"),
    ("social", "Social"),
    ("architecture", "Architecture"),
    ("photography", "Photography"),
)

VERTICAL_BADGE_RULE_KEYS = (
    "task_unassigned_vertical",
    "audit_unassigned_vertical",
)

BADGE4_VERTICAL_KEYS = frozenset(key for key, _label in BADGE4_VERTICAL_CHIPS)


def vertical_role_map() -> dict[str, list[str]]:
    """Role lists per vertical — mirrors TaskFilterSet.filter_by_vertical."""
    return {
        "design": [UserRoleChoices.DESIGN_LEAD, UserRoleChoices.JR_DESIGNER],
        "production": [
            UserRoleChoices.PRODUCTION_LEAD,
            UserRoleChoices.JR_PRODUCTION,
        ],
        "social": [
            UserRoleChoices.DESIGN_LEAD,
            UserRoleChoices.PROJECT_MANAGER,
        ],
        "architecture": [
            UserRoleChoices.PROJECT_MANAGER,
            UserRoleChoices.DESIGN_LEAD,
        ],
        "photography": [
            UserRoleChoices.PHOTOGRAPHER_LEAD,
            UserRoleChoices.JR_PHOTOGRAPHER,
        ],
        "warehouse": [UserRoleChoices.WAREHOUSE],
    }


def all_mapped_vertical_roles() -> list[str]:
    roles: list[str] = []
    for role_list in vertical_role_map().values():
        roles.extend(role_list)
    return roles


def get_confirmed_vertical_for_task(task) -> str | None:
    """Return chip-selected vertical from the latest resolved vertical badge, if any."""
    if task is None or not getattr(task, "pk", None):
        return None

    from ai_agents.models import Badge
    from django.contrib.contenttypes.models import ContentType

    ct = ContentType.objects.get_for_model(task)
    badge = (
        Badge.objects.filter(
            content_type=ct,
            object_id=task.pk,
            rule_key__in=VERTICAL_BADGE_RULE_KEYS,
            resolved_at__isnull=False,
            resolution_data__action="set_vertical",
        )
        .order_by("-resolved_at")
        .first()
    )
    if badge is None:
        return None

    vertical = (badge.resolution_data or {}).get("vertical")
    if vertical not in BADGE4_VERTICAL_KEYS:
        return None
    return vertical


def task_ids_with_confirmed_vertical(vertical_keys: list[str] | None = None) -> list[int]:
    """Task IDs whose effective vertical comes from a resolved vertical badge."""
    from ai_agents.models import Badge
    from django.contrib.contenttypes.models import ContentType
    from project.models.task import Task

    ct = ContentType.objects.get_for_model(Task)
    qs = Badge.objects.filter(
        content_type=ct,
        rule_key__in=VERTICAL_BADGE_RULE_KEYS,
        resolved_at__isnull=False,
        resolution_data__action="set_vertical",
    )
    if vertical_keys:
        qs = qs.filter(resolution_data__vertical__in=vertical_keys)
    return list(qs.values_list("object_id", flat=True).distinct())


def role_derived_vertical_keys(task) -> frozenset[str]:
    """Vertical keys inferred from the task assignee's role (no badge override)."""
    assignee = getattr(task, "assignee", None)
    if assignee is None:
        return frozenset({"unassigned"})

    role = getattr(assignee, "role", None)
    if not role:
        return frozenset({"other"})

    matched = {
        vertical
        for vertical, roles in vertical_role_map().items()
        if role in roles
    }
    if not matched:
        return frozenset({"other"})
    return frozenset(matched)


def get_task_vertical_keys(task) -> frozenset[str]:
    """Effective vertical keys: badge chip override first, else assignee role mapping."""
    confirmed = get_confirmed_vertical_for_task(task)
    if confirmed:
        return frozenset({confirmed})
    return role_derived_vertical_keys(task)


def vertical_confirmed_for_task(task) -> bool:
    """True when a vertical badge was resolved with an explicit chip selection."""
    return get_confirmed_vertical_for_task(task) is not None


def task_has_unassigned_vertical(task, *, vertical_confirmed: bool = False) -> bool:
    """True when the task needs vertical triage under audit rules."""
    if vertical_confirmed:
        return False
    keys = get_task_vertical_keys(task)
    if keys in (frozenset({"unassigned"}), frozenset({"other"})):
        return True
    if len(keys) == 1:
        return False
    return True


def badge4_vertical_chip_keys(task) -> list[str]:
    """Vertical chip keys to show for Badge-4 resolution."""
    keys = get_task_vertical_keys(task)
    allowed = set(BADGE4_VERTICAL_KEYS)
    if keys in (frozenset({"unassigned"}), frozenset({"other"})):
        return [key for key, _label in BADGE4_VERTICAL_CHIPS]
    return sorted(keys & allowed) or [key for key, _label in BADGE4_VERTICAL_CHIPS]
