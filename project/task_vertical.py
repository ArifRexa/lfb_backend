"""Task vertical classification shared by TaskFilterSet and audit rules."""

from __future__ import annotations

from user.constants import UserRoleChoices

VERTICAL_FILTER_CHOICES = (
    ("unassigned", "Unassigned"),
    ("design", "Design"),
    ("production", "Production"),
    ("photography", "Photography"),
    ("warehouse", "Warehouse"),
    ("other", "Other"),
)


def vertical_role_map() -> dict[str, list[str]]:
    """Role lists per vertical — mirrors TaskFilterSet.filter_by_vertical."""
    return {
        "design": [UserRoleChoices.DESIGN_LEAD, UserRoleChoices.JR_DESIGNER],
        "production": [
            UserRoleChoices.PHOTOGRAPHER_LEAD,
            UserRoleChoices.JR_PRODUCTION,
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


def get_task_vertical_keys(task) -> frozenset[str]:
    """Return vertical filter keys for a task, using assignee role mapping."""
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


def task_has_unassigned_vertical(task, *, vertical_confirmed: bool = False) -> bool:
    """True when the task needs vertical triage under audit rules."""
    keys = get_task_vertical_keys(task)
    if keys in (frozenset({"unassigned"}), frozenset({"other"})):
        return True
    if len(keys) == 1:
        return False
    return not vertical_confirmed
