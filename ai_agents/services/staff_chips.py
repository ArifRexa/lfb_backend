"""
Staff portal chip generator.

Mirror of `client_chips.py` but for internal users (Owner, PM, Design Lead,
Production, Warehouse, Photographer, etc.). Produces 3-4 pre-loaded
suggestion chips based on the caller's role plus a small set of live-signal
chips driven by what's actually on their plate (open badges, overdue tasks,
work due today).

Same chip shape and merge/dedupe/sort/trim semantics as `client_chips.py`
so the frontend can render both with a single component.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from django.utils import timezone

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Role groups — collapse the 12 staff roles into a handful of chip personas
# ---------------------------------------------------------------------------

ROLE_GROUP_LEADERSHIP = "leadership"
ROLE_GROUP_PROJECT_MANAGER = "project_manager"
ROLE_GROUP_DESIGN = "design"
ROLE_GROUP_PRODUCTION = "production"
ROLE_GROUP_WAREHOUSE = "warehouse"
ROLE_GROUP_PHOTOGRAPHY = "photography"
ROLE_GROUP_OTHER = "other"


_ROLE_TO_GROUP: Dict[str, str] = {
    UserRoleChoices.SUPER_ADMIN: ROLE_GROUP_LEADERSHIP,
    UserRoleChoices.ADMIN: ROLE_GROUP_LEADERSHIP,
    UserRoleChoices.OWNER: ROLE_GROUP_LEADERSHIP,
    UserRoleChoices.PROJECT_MANAGER: ROLE_GROUP_PROJECT_MANAGER,
    UserRoleChoices.DESIGN_LEAD: ROLE_GROUP_DESIGN,
    UserRoleChoices.JR_DESIGNER: ROLE_GROUP_DESIGN,
    UserRoleChoices.PRODUCTION_LEAD: ROLE_GROUP_PRODUCTION,
    UserRoleChoices.JR_PRODUCTION: ROLE_GROUP_PRODUCTION,
    UserRoleChoices.PHOTOGRAPHER_LEAD: ROLE_GROUP_PHOTOGRAPHY,
    UserRoleChoices.JR_PHOTOGRAPHER: ROLE_GROUP_PHOTOGRAPHY,
    UserRoleChoices.WAREHOUSE: ROLE_GROUP_WAREHOUSE,
    UserRoleChoices.OTHER: ROLE_GROUP_OTHER,
}


def _role_group(user) -> str:
    role = getattr(user, "role", None)
    return _ROLE_TO_GROUP.get(role, ROLE_GROUP_OTHER)


# ---------------------------------------------------------------------------
# Chip shape (same as client_chips)
# ---------------------------------------------------------------------------


def _chip(id: str, label: str, prompt: str, *, icon: str = "", priority: int = 5) -> Dict[str, Any]:
    return {
        "id": id,
        "label": label,
        "prompt": prompt,
        "icon": icon,
        "priority": priority,
    }


# ---------------------------------------------------------------------------
# Per-role-group default chip sets
# ---------------------------------------------------------------------------

_GROUP_DEFAULT_CHIPS: Dict[str, List[Dict[str, Any]]] = {
    ROLE_GROUP_LEADERSHIP: [
        _chip("pipeline-overview", "Pipeline overview", "Give me a snapshot of every project in flight and where each one stands.", icon="activity", priority=1),
        _chip("needs-approval", "What needs my approval?", "What's waiting on my approval right now — projects, proposals, anything?", icon="check-circle", priority=2),
        _chip("blocked-projects", "What's blocked?", "Show me every project that's blocked and who needs to act.", icon="alert", priority=3),
        _chip("financial-summary", "Financial summary", "Summarize open invoices, unpaid bills, and revenue this month.", icon="dollar-sign", priority=4),
    ],
    ROLE_GROUP_PROJECT_MANAGER: [
        _chip("needs-approval", "Needs my approval", "What needs my approval right now — tasks, proposals, anything?", icon="check-circle", priority=1),
        _chip("blocked-projects", "Blocked projects", "Which of my projects are blocked, and who's holding them up?", icon="alert", priority=2),
        _chip("in-revision", "In revision", "Show me projects currently in revision and what needs to change.", icon="edit", priority=3),
        _chip("upcoming-deadlines", "This week's deadlines", "What deadlines are coming up across my projects this week?", icon="calendar", priority=4),
    ],
    ROLE_GROUP_DESIGN: [
        _chip("my-active-tasks", "My active tasks", "Show me the design tasks I'm working on right now.", icon="layers", priority=1),
        _chip("due-this-week", "Due this week", "Which of my tasks are due this week?", icon="calendar", priority=2),
        _chip("revisions-pending", "Revisions to do", "Show me tasks that came back for revisions.", icon="edit", priority=3),
        _chip("submitted-awaiting", "Awaiting review", "Which of my tasks are submitted and waiting on review?", icon="clock", priority=4),
    ],
    ROLE_GROUP_PRODUCTION: [
        _chip("production-queue", "Production queue", "Show me what's in the production queue right now.", icon="package", priority=1),
        _chip("pos-to-receive", "POs to receive", "Which purchase orders are open and expected to arrive soon?", icon="truck", priority=2),
        _chip("ready-to-ship", "Ready to ship", "What's ready to ship today?", icon="send", priority=3),
        _chip("my-active-tasks", "My active tasks", "Show me the production tasks I'm working on.", icon="layers", priority=4),
    ],
    ROLE_GROUP_WAREHOUSE: [
        _chip("receive-today", "Items to receive today", "Which incoming POs or items am I expecting today?", icon="download", priority=1),
        _chip("ship-today", "Items to ship today", "What needs to go out the door today?", icon="send", priority=2),
        _chip("low-stock", "Low stock alerts", "Are there any items running low on stock?", icon="alert", priority=3),
        _chip("my-active-tasks", "My active tasks", "Show me my warehouse tasks.", icon="layers", priority=4),
    ],
    ROLE_GROUP_PHOTOGRAPHY: [
        _chip("upcoming-shoots", "Upcoming shoots", "What shoots are coming up on my schedule?", icon="camera", priority=1),
        _chip("my-active-tasks", "My active tasks", "Show me the photography tasks I'm working on.", icon="layers", priority=2),
        _chip("assets-to-deliver", "Assets to deliver", "Which photo assets do I still need to deliver?", icon="upload", priority=3),
        _chip("revisions-pending", "Revisions to do", "Show me photography tasks that came back for revisions.", icon="edit", priority=4),
    ],
    ROLE_GROUP_OTHER: [
        _chip("my-active-tasks", "My active tasks", "Show me the tasks I'm working on right now.", icon="layers", priority=1),
        _chip("due-this-week", "Due this week", "Which of my tasks are due this week?", icon="calendar", priority=2),
        _chip("my-projects", "My projects", "Show me the projects I'm assigned to.", icon="briefcase", priority=3),
    ],
}


# ---------------------------------------------------------------------------
# Live-signal overrides — driven by real data on this user's plate
# ---------------------------------------------------------------------------


def _dynamic_chips_for(user) -> List[Dict[str, Any]]:
    """Return high-value chips driven by what this staff user actually has open."""
    chips: List[Dict[str, Any]] = []

    # --- Open badges I own --------------------------------------------------
    try:
        from ai_agents.models import Badge, BadgeType

        open_badges = (
            Badge.objects.filter(owner=user, resolved_at__isnull=True)
            .exclude(badge_type=BadgeType.INFO)
        )
        open_count = open_badges.count()
        if open_count:
            blocking_count = open_badges.filter(badge_type=BadgeType.BLOCKING).count()
            label = (
                f"{blocking_count} blocking badge{'s' if blocking_count != 1 else ''}"
                if blocking_count
                else f"{open_count} open badge{'s' if open_count != 1 else ''}"
            )
            chips.append(
                _chip(
                    "open-badges",
                    label,
                    "Show me my open badges and what each one needs.",
                    icon="alert-circle",
                    priority=0,
                )
            )
    except Exception as exc:
        logger.debug("staff chips: badge check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- Overdue / due-today tasks -----------------------------------------
    try:
        from project.constants import TaskStatusChoices
        from project.models.task import Task

        terminal = [
            TaskStatusChoices.COMPLETED,
            TaskStatusChoices.CANCELLED,
            TaskStatusChoices.ARCHIVED,
        ]
        now = timezone.now()
        end_of_today = now.replace(hour=23, minute=59, second=59, microsecond=0)

        my_open_tasks = Task.objects.filter(assignee=user).exclude(status__in=terminal)

        overdue_count = my_open_tasks.filter(due_at__lt=now).count()
        if overdue_count:
            chips.append(
                _chip(
                    "overdue-tasks",
                    f"{overdue_count} overdue task{'s' if overdue_count != 1 else ''}",
                    "Show me my overdue tasks ordered by how late they are.",
                    icon="alert",
                    priority=0,
                )
            )

        due_today_count = my_open_tasks.filter(
            due_at__gte=now, due_at__lte=end_of_today
        ).count()
        if due_today_count:
            chips.append(
                _chip(
                    "due-today",
                    f"{due_today_count} due today",
                    "What do I need to finish today?",
                    icon="clock",
                    priority=1,
                )
            )
    except Exception as exc:
        logger.debug("staff chips: task check failed for %s: %s", getattr(user, "id", "?"), exc)

    return chips


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_chips(user, *, limit: int = 4) -> Dict[str, Any]:
    """Return chip payload for a non-CLIENT staff user.

    Output shape mirrors `client_chips.get_chips()` so the frontend can render
    either with the same component:

        {
          "persona": null,                   # personas are CLIENT-only
          "persona_reason": "",
          "role_group": "design",            # which staff group drove the defaults
          "chips": [ ... ],
        }

    CLIENT users get an empty list — they should hit the client chips path.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return {"persona": None, "persona_reason": "", "role_group": None, "chips": []}

    if getattr(user, "role", None) == UserRoleChoices.CLIENT:
        return {"persona": None, "persona_reason": "", "role_group": None, "chips": []}

    group = _role_group(user)
    defaults = list(_GROUP_DEFAULT_CHIPS.get(group, _GROUP_DEFAULT_CHIPS[ROLE_GROUP_OTHER]))
    dynamic = _dynamic_chips_for(user)

    seen: set[str] = set()
    merged: List[Dict[str, Any]] = []
    for chip in dynamic + defaults:
        if chip["id"] in seen:
            continue
        seen.add(chip["id"])
        merged.append(chip)

    merged.sort(key=lambda c: c.get("priority", 99))

    return {
        "persona": None,
        "persona_reason": "",
        "role_group": group,
        "chips": merged[: max(1, int(limit))],
    }
