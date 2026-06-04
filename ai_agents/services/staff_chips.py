"""
Staff portal chip generator.

Mirror of `client_chips.py` but for internal users (Owner, PM, Design Lead,
Production, Warehouse, Photographer, etc.). Produces 3-4 pre-loaded
suggestion chips based on the caller's role plus a live-signal layer driven
by what is actually on their plate right now:

  Dynamic signals (highest priority, user-specific):
    - Blocking/warning badges they own or are routed to
    - Tasks they need to rework (REVISIONS_REQUIRED)
    - Tasks they assigned that need their approval (AWAITING_APPROVAL)
    - Overdue tasks assigned to them
    - Tasks due today assigned to them
    - Stale in-progress tasks (>3 days without an update)
    - Tasks they submitted that are waiting for feedback (REVIEW/SUBMITTED)

  Static defaults (role-group fallback, shown when dynamic signals are empty):
    Role groups: leadership, project_manager, design, production, warehouse,
    photography, other.

Same chip shape and merge/dedupe/sort/trim semantics as client_chips.py so
the frontend renders both with a single component.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict, List

from django.utils import timezone

from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Role groups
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
    return _ROLE_TO_GROUP.get(getattr(user, "role", None), ROLE_GROUP_OTHER)


# ---------------------------------------------------------------------------
# Chip shape
# ---------------------------------------------------------------------------


def _chip(id: str, label: str, prompt: str, *, icon: str = "", priority: int = 5) -> Dict[str, Any]:
    return {"id": id, "label": label, "prompt": prompt, "icon": icon, "priority": priority}


# ---------------------------------------------------------------------------
# Per-role-group default chip sets (static fallback)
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
# Live-signal overrides — truly user-specific, driven by real data
# ---------------------------------------------------------------------------


def _dynamic_chips_for(user) -> List[Dict[str, Any]]:
    """
    Return high-priority chips driven by what this specific user actually has
    open right now. Every chip here is uniquely theirs — based on their own
    tasks, badges, and assignments — not their role group.

    Priority ladder (lower = more urgent):
      0 — revisions needed, badges, awaiting their approval
      1 — overdue tasks, stale work
      2 — due today, submitted tasks waiting feedback
    """
    chips: List[Dict[str, Any]] = []
    now = timezone.now()

    # --- 1. Open badges owned by or routed to this user ---------------------
    try:
        from django.db.models import Q
        from ai_agents.models import Badge, BadgeType

        open_badges = Badge.objects.filter(
            Q(owner=user) | Q(routed_to=user),
            resolved_at__isnull=True,
        ).exclude(badge_type=BadgeType.INFO).distinct()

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
                    "Show me my open badges and what each one needs from me.",
                    icon="alert-circle",
                    priority=0,
                )
            )
    except Exception as exc:
        logger.debug("staff chips: badge check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- 2. Task-based signals (single queryset, reused for all checks) -----
    try:
        from project.constants import TaskStatusChoices
        from project.models.task import Task

        terminal = [
            TaskStatusChoices.COMPLETED,
            TaskStatusChoices.CANCELLED,
            TaskStatusChoices.ARCHIVED,
        ]
        end_of_today = now.replace(hour=23, minute=59, second=59, microsecond=0)

        my_open = Task.objects.filter(assignee=user).exclude(status__in=terminal)

        # Revisions required — highest urgency for the assignee
        revisions = my_open.filter(status=TaskStatusChoices.REVISIONS_REQUIRED)
        rev_count = revisions.count()
        if rev_count:
            first_rev = revisions.select_related("project").first()
            pname = first_rev.project.name if first_rev and first_rev.project else None
            if rev_count == 1 and pname:
                label = f"Rework needed: {pname[:30]}"
                prompt = f"What do I need to fix on the revision task for {pname}?"
            else:
                label = f"{rev_count} tasks need rework"
                prompt = "Show me all my tasks that came back for revisions — what needs to change on each?"
            chips.append(_chip("revisions-required", label, prompt, icon="rotate-ccw", priority=0))

        # Overdue tasks
        overdue_count = my_open.filter(due_at__lt=now).count()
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

        # Stale in-progress (started but no update in >3 days)
        stale_cutoff = now - timedelta(days=3)
        stale_count = my_open.filter(
            status=TaskStatusChoices.IN_PROGRESS,
            updated_at__lt=stale_cutoff,
        ).count()
        if stale_count:
            chips.append(
                _chip(
                    "stale-tasks",
                    f"{stale_count} stalled task{'s' if stale_count != 1 else ''}",
                    "Show me the tasks I've been working on for a while without an update.",
                    icon="pause-circle",
                    priority=1,
                )
            )

        # Due today
        due_today_count = my_open.filter(due_at__gte=now, due_at__lte=end_of_today).count()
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

        # Submitted / waiting for feedback — reassures the user what's in review
        waiting_review = my_open.filter(
            status__in=[TaskStatusChoices.REVIEW, TaskStatusChoices.SUBMITTED]
        )
        waiting_count = waiting_review.count()
        if waiting_count:
            first_waiting = waiting_review.select_related("project").first()
            pname = first_waiting.project.name if first_waiting and first_waiting.project else None
            if waiting_count == 1 and pname:
                label = f"Awaiting review: {pname[:28]}"
                prompt = f"What's the status of my submitted task on {pname}? Has it been reviewed?"
            else:
                label = f"{waiting_count} tasks in review"
                prompt = "Which of my submitted tasks are still waiting for feedback?"
            chips.append(_chip("waiting-review", label, prompt, icon="eye", priority=2))

    except Exception as exc:
        logger.debug("staff chips: task check failed for %s: %s", getattr(user, "id", "?"), exc)

    # --- 3. Tasks I assigned that need my sign-off --------------------------
    try:
        from project.constants import TaskStatusChoices
        from project.models.task import Task

        awaiting_my_approval = Task.objects.filter(
            assigned_by=user,
            status=TaskStatusChoices.AWAITING_APPROVAL,
        ).select_related("project")
        approval_count = awaiting_my_approval.count()
        if approval_count:
            first = awaiting_my_approval.first()
            pname = first.project.name if first and first.project else None
            if approval_count == 1 and pname:
                label = f"Approve task: {pname[:30]}"
                prompt = f"There's a task on {pname} waiting for my approval. Show me what it needs."
            else:
                label = f"{approval_count} task{'s' if approval_count != 1 else ''} need your approval"
                prompt = "Show me the tasks waiting for my approval."
            chips.append(_chip("approve-tasks", label, prompt, icon="check-square", priority=0))
    except Exception as exc:
        logger.debug("staff chips: approval check failed for %s: %s", getattr(user, "id", "?"), exc)

    return chips


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_chips(user, *, limit: int = 4) -> Dict[str, Any]:
    """Return chip payload for a non-CLIENT staff user.

    Output shape mirrors client_chips.get_chips():

        {
          "persona": null,
          "persona_reason": "",
          "role_group": "design",
          "chips": [ ... ],
        }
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
