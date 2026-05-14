"""
Task routing / availability tools for Bravo.

CheckTeamAvailabilityTool — surfaces workload data so Bravo can explain
assignment recommendations to the user before committing.

Usage by the LLM:
  "Who should I assign this photography task to?"
  → call check_team_availability(task_type='photography')
  → returns ranked candidates with active task counts and pipeline-clear dates
  → Bravo presents the recommendation and asks for confirmation
"""

import logging
from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from project.constants import TaskTypeChoices
from project.services.task_routing import (
    DESIGNER_ROLES,
    TASK_TYPE_ROLE_MAP,
    get_user_workload,
    pick_best_candidate,
    route_task,
)
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)

# Human-readable label for each task type shown in Bravo's responses
_TASK_TYPE_LABELS = {v: label for v, label in TaskTypeChoices.choices}

# Friendly role-name → roles list, for when the user asks by role name not task type
_ROLE_NAME_MAP: dict[str, list[str]] = {
    "photographer":       [UserRoleChoices.PHOTOGRAPHER_LEAD, UserRoleChoices.JR_PHOTOGRAPHER],
    "photography":        [UserRoleChoices.PHOTOGRAPHER_LEAD, UserRoleChoices.JR_PHOTOGRAPHER],
    "designer":           DESIGNER_ROLES,
    "design":             DESIGNER_ROLES,
    "production":         [UserRoleChoices.PRODUCTION_LEAD],
    "production lead":    [UserRoleChoices.PRODUCTION_LEAD],
    "warehouse":          [UserRoleChoices.WAREHOUSE],
    "project manager":    [UserRoleChoices.PROJECT_MANAGER],
    "pm":                 [UserRoleChoices.PROJECT_MANAGER],
}


def _resolve_roles(task_type: Optional[str], role_name: Optional[str]) -> tuple[list[str], str]:
    """Return (roles_list, label) from task_type or role_name."""
    if task_type:
        task_type = task_type.lower().strip()
        if task_type == TaskTypeChoices.DESIGN:
            return DESIGNER_ROLES, "Design team"
        roles = TASK_TYPE_ROLE_MAP.get(task_type, [])
        label = _TASK_TYPE_LABELS.get(task_type, task_type.title())
        return roles, label

    if role_name:
        key = role_name.lower().strip()
        roles = _ROLE_NAME_MAP.get(key, [])
        return roles, role_name.title()

    return [], "Unknown"


class CheckTeamAvailabilityInput(BaseModel):
    task_type: Optional[str] = Field(
        default=None,
        description=(
            "Task type to check availability for. "
            "One of: production, photography, video_edit, warehouse, design, social_post, system."
        ),
    )
    role_name: Optional[str] = Field(
        default=None,
        description=(
            "Friendly role name if task_type is unknown. "
            "E.g. 'photographer', 'designer', 'production lead', 'warehouse'."
        ),
    )


class CheckTeamAvailabilityTool(BaseTool):
    """
    Returns workload data for all team members who handle a given task type or role.
    Use this before assigning a task so Bravo can explain the recommendation.
    """

    name: str = "check_team_availability"
    description: str = """
Check workload and availability of team members for a task type or role.
Returns each candidate's active task count, pipeline-clear date, and a recommended pick.
Use this when the user asks "who should I assign this to?" or before auto-routing a task.

Provide either:
- task_type: production | photography | video_edit | warehouse | design | social_post | system
- role_name: photographer | designer | production lead | warehouse | pm
"""
    args_schema: Type[BaseModel] = CheckTeamAvailabilityInput

    def _run(
        self,
        task_type: Optional[str] = None,
        role_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._check_sync(task_type, role_name)

    async def _arun(
        self,
        task_type: Optional[str] = None,
        role_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._check_sync)(task_type, role_name)

    def _check_sync(
        self,
        task_type: Optional[str] = None,
        role_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not task_type and not role_name:
            return {"error": "Provide either task_type or role_name."}

        roles, label = _resolve_roles(task_type, role_name)
        if not roles:
            return {
                "error": f"No roles found for task_type={task_type!r} / role_name={role_name!r}. "
                         f"Valid task types: {', '.join(TaskTypeChoices.values)}"
            }

        from user.models import User
        from django.db.models import Count, Max, Q
        from project.services.task_routing import _ACTIVE_STATUSES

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

        if not candidates.exists():
            return {
                "error": f"No active team members found for {label}.",
                "roles_searched": roles,
            }

        result_list = []
        best_id = candidates.first().id

        for u in candidates:
            pipeline_str = None
            days_until_free = None
            if u.pipeline_end:
                from django.utils import timezone
                delta = (u.pipeline_end - timezone.now()).days
                days_until_free = max(0, delta)
                pipeline_str = u.pipeline_end.date().isoformat()

            result_list.append({
                "user_id": u.id,
                "name": u.name,
                "role": u.get_role_display(),
                "active_tasks": u.active_tasks,
                "pipeline_clears": pipeline_str,
                "days_until_free": days_until_free,
                "recommended": u.id == best_id,
            })

        best = result_list[0]
        if best["active_tasks"] == 0:
            reason = f"{best['name']} has no active tasks — fully available."
        elif best["days_until_free"] is not None:
            reason = (
                f"{best['name']} has the fewest active tasks ({best['active_tasks']}) "
                f"and clears their pipeline on {best['pipeline_clears']} "
                f"({best['days_until_free']} day(s) from now)."
            )
        else:
            reason = f"{best['name']} has the fewest active tasks ({best['active_tasks']})."

        return {
            "team": label,
            "candidates": result_list,
            "recommended": {
                "user_id": best["user_id"],
                "name": best["name"],
                "reason": reason,
            },
        }
