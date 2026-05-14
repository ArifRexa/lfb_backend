"""
Task assignment routing service (K5).

route_task(task_type, preferred_user_id=None) is the single entry point.
Every task creation path calls it — CreateTaskTool, task_planner, proposal_to_project.

Routing priority:
  1. Explicit override   — caller passed preferred_user_id
  2. Type → role → DB   — fully dynamic, no hardcoded names
  3. Design special case — load-balanced across all designers (pick_best_candidate)
  4. Fallback            — first active PROJECT_MANAGER

pick_best_candidate(roles) ranks users by:
  a. Fewest active tasks (pending + in_progress + paused)
  b. Earliest pipeline_end (latest due_at across their active tasks)
  → person with lightest load and soonest availability wins.
  Works for 1 or many users with the same role.
"""

import logging
from django.db.models import Count, Max, Q

from project.constants import TaskTypeChoices
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)

# Active statuses that contribute to a user's workload
_ACTIVE_STATUSES = [
    "pending",
    "in_progress",
    "paused",
    "blocked",
]

# Maps task_type → role value(s) to query.
# List allows fallback across multiple roles (ordered by preference).
TASK_TYPE_ROLE_MAP: dict[str, list[str]] = {
    TaskTypeChoices.PRODUCTION:  [UserRoleChoices.PRODUCTION_LEAD],
    TaskTypeChoices.PHOTOGRAPHY: [UserRoleChoices.PHOTOGRAPHER_LEAD, UserRoleChoices.JR_PHOTOGRAPHER],
    TaskTypeChoices.VIDEO_EDIT:  [UserRoleChoices.PHOTOGRAPHER_LEAD, UserRoleChoices.JR_PHOTOGRAPHER],
    TaskTypeChoices.WAREHOUSE:   [UserRoleChoices.WAREHOUSE],
    TaskTypeChoices.SOCIAL_POST: [UserRoleChoices.WAREHOUSE],      # Will's pool (WAREHOUSE role)
    TaskTypeChoices.SYSTEM:      [UserRoleChoices.PROJECT_MANAGER],
    # DESIGN is handled separately via pick_best_candidate across design roles
}

# All designer roles — used for load-balanced design routing
DESIGNER_ROLES = [
    UserRoleChoices.DESIGN_LEAD,
    UserRoleChoices.JR_DESIGNER,
]


def get_user_workload(user) -> dict:
    """
    Return workload snapshot for a single user.
    Useful for the CheckTeamAvailabilityTool to surface data to Bravo.
    """
    from django.utils import timezone

    active_qs = user.assigned_tasks.filter(status__in=_ACTIVE_STATUSES)
    active_count = active_qs.count()
    pipeline_end = active_qs.aggregate(end=Max("due_at"))["end"]

    days_until_free = None
    if pipeline_end:
        delta = (pipeline_end - timezone.now()).days
        days_until_free = max(0, delta)

    return {
        "user_id": user.id,
        "name": user.name,
        "role": user.role,
        "role_display": user.get_role_display(),
        "active_tasks": active_count,
        "pipeline_end": pipeline_end.date().isoformat() if pipeline_end else None,
        "days_until_free": days_until_free,
    }


def pick_best_candidate(roles: list[str]):
    """
    Return the most available active user whose role is in `roles`.

    Ranking (ascending — lower = better):
      1. active_tasks  — fewest in-flight tasks
      2. pipeline_end  — earliest pipeline clearance (NULLs rank first = totally free)
    """
    from user.models import User

    candidates = (
        User.objects.filter(
            role__in=roles,
            is_active=True,
            access_halt_reason="",
        )
        .annotate(
            active_tasks=Count(
                "assigned_tasks",
                filter=Q(assigned_tasks__status__in=_ACTIVE_STATUSES),
            ),
            pipeline_end=Max(
                "assigned_tasks__due_at",
                filter=Q(assigned_tasks__status__in=_ACTIVE_STATUSES),
            ),
        )
        .order_by("active_tasks", "pipeline_end")
    )

    best = candidates.first()
    if best:
        logger.debug(
            "[route_task] picked %s (role=%s, active_tasks=%s, pipeline_end=%s)",
            best.name,
            best.role,
            best.active_tasks,
            best.pipeline_end,
        )
    return best


def infer_task_type(name: str, description: str = "") -> str | None:
    """
    Infer TaskTypeChoices value from task title and description.

    Keyword sets are ordered most-specific first so that e.g. "social post photo"
    hits SOCIAL_POST before PHOTOGRAPHY.  Returns None when no keywords match
    (caller falls through to PM fallback in route_task).
    """
    text = f"{name} {description}".lower()

    # Video comes first — "reel" in video context beats social "reel"
    _VIDEO = {"video", "footage", "clip", "edit video", "video edit", "reel edit", "animation"}
    if any(kw in text for kw in _VIDEO):
        return TaskTypeChoices.VIDEO_EDIT

    # Social / content — checked after video so "reel edit" doesn't land here
    _SOCIAL = {"social", "instagram", "tiktok", "facebook", "caption", "social post", "story"}
    if any(kw in text for kw in _SOCIAL):
        return TaskTypeChoices.SOCIAL_POST

    _PHOTOGRAPHY = {"photo", "shoot", "photography", "camera", "headshot", "portrait", "product shot"}
    if any(kw in text for kw in _PHOTOGRAPHY):
        return TaskTypeChoices.PHOTOGRAPHY

    # Design checked before production: "mockup", "logo", etc. are clear design signals
    # even when the word "apparel" or "merch" also appears in the description.
    _DESIGN = {
        "design", "logo", "brand", "branding", "mockup", "graphic", "illustration",
        "banner", "flyer", "poster", "artwork", "layout", "typography", "color palette",
        "identity", "visual", "print design", "brochure", "business card",
    }
    if any(kw in text for kw in _DESIGN):
        return TaskTypeChoices.DESIGN

    # Production: specific manufacturing / fulfilment signals that don't overlap with design.
    # "apparel" excluded — too generic (can mean design-for-apparel or produce-apparel).
    _PRODUCTION = {
        "production", "merch", "merchandise", "embroidery", "screen print",
        "dtg", "fulfillment", "garment", "t-shirt", "hoodie", "hat", "cap", "uniform",
        "manufacture",
    }
    if any(kw in text for kw in _PRODUCTION):
        return TaskTypeChoices.PRODUCTION

    # Warehouse: receiving / shipping / inventory (after production so "ship merchandise" → production)
    _WAREHOUSE = {
        "warehouse", "inventory", "pack", "ship", "shipping", "stock", "receive",
        "pick", "dispatch", "freight", "delivery prep",
    }
    if any(kw in text for kw in _WAREHOUSE):
        return TaskTypeChoices.WAREHOUSE

    return None


def route_task(task_type: str | None, preferred_user_id: int | None = None):
    """
    Return the best User for a task given its type.

    Args:
        task_type:          One of TaskTypeChoices values, or None.
        preferred_user_id:  If set, skip routing and return this user directly
                            (explicit override — caller knows who they want).

    Returns:
        User instance or None if no suitable user found.
    """
    from user.models import User

    # 1. Explicit override
    if preferred_user_id:
        user = User.objects.filter(pk=preferred_user_id, is_active=True, access_halt_reason="").first()
        if user:
            logger.debug("[route_task] explicit override → %s", user.name)
            return user
        logger.warning("[route_task] preferred_user_id=%s not found or inactive", preferred_user_id)

    # 2. Design — load-balanced across ALL designer roles
    if task_type == TaskTypeChoices.DESIGN:
        user = pick_best_candidate(DESIGNER_ROLES)
        if user:
            return user

    # 3. Type → role pool → workload-aware pick
    if task_type:
        roles = TASK_TYPE_ROLE_MAP.get(task_type)
        if roles:
            user = pick_best_candidate(roles)
            if user:
                return user
            logger.warning("[route_task] no active user found for task_type=%s roles=%s", task_type, roles)

    # 4. Fallback → first active PROJECT_MANAGER
    from user.models import User
    fallback = User.objects.filter(
        role=UserRoleChoices.PROJECT_MANAGER,
        is_active=True,
        access_halt_reason="",
    ).first()

    if fallback:
        logger.debug("[route_task] fallback → PM %s", fallback.name)
    else:
        logger.warning("[route_task] no fallback PM found — task will be unassigned")

    return fallback
