"""
Client-portal read tools — lightweight views into project activity and progress.

GetTaskProgressTool   — task status counts per project (no task content exposed)
GetRecentActivityTool — chronological feed of project status changes
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Type
from datetime import timedelta

from django.db.models import Q, Count
from django.utils import timezone
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import get_acting_user, is_client
from ai_agents.services.client_permissions import tenant_owner_for
from project.models import Task, Project, ProjectStatusTracking
from project.constants import TaskStatusChoices


# ---------------------------------------------------------------------------
# GetTaskProgressTool
# ---------------------------------------------------------------------------

class GetTaskProgressInput(BaseModel):
    project_id: Optional[int] = Field(
        default=None,
        description="Filter to a specific project ID. If omitted, aggregates across all client projects.",
    )
    include_subtasks: bool = Field(
        default=False,
        description="If True, also count subtasks (child tasks). Default False counts only top-level tasks.",
    )


class GetTaskProgressTool(BaseTool):
    name: str = "get_task_progress"
    description: str = """
    Get a summary of task progress on the client's project(s).

    Returns task counts by status (pending, in_progress, blocked, completed, archived)
    and an overall completion percentage. Does NOT expose task names, assignees,
    or any internal task content — only aggregate counts.

    Use this when a client asks:
    - "How is my project going?"
    - "What's the progress on project X?"
    - "How many tasks are done?"

    Returns: total, pending, in_progress, blocked, completed, archived counts
    and completion_pct per project (or aggregated if no project_id given).
    """
    args_schema: Type[BaseModel] = GetTaskProgressInput

    def _run(
        self,
        project_id: Optional[int] = None,
        include_subtasks: bool = False,
    ) -> Dict[str, Any]:
        user = get_acting_user()
        effective_user = (tenant_owner_for(user) or user) if (user and is_client(user)) else user

        qs = Task.objects.filter(is_active=True)

        # Client scope
        if effective_user and is_client(user):
            qs = qs.filter(project__client=effective_user)

        if project_id:
            qs = qs.filter(project_id=project_id)

        if not include_subtasks:
            qs = qs.filter(parent__isnull=True)

        status_counts = (
            qs.values("project_id", "project__code", "project__name", "status")
            .annotate(count=Count("id"))
        )

        # Group by project
        projects: Dict[int, Dict] = {}
        for row in status_counts:
            pid = row["project_id"]
            if pid not in projects:
                projects[pid] = {
                    "project_id": pid,
                    "project_code": row["project__code"],
                    "project_name": row["project__name"],
                    "total": 0,
                    "pending": 0,
                    "in_progress": 0,
                    "blocked": 0,
                    "completed": 0,
                    "archived": 0,
                }
            status = row["status"]
            count = row["count"]
            projects[pid]["total"] += count
            if status in projects[pid]:
                projects[pid][status] += count

        for proj in projects.values():
            total = proj["total"]
            done = proj["completed"] + proj["archived"]
            proj["completion_pct"] = round((done / total * 100) if total else 0, 1)

        result = list(projects.values())

        if not result:
            return {"projects": [], "message": "No tasks found."}

        # If single project, return flat; otherwise list
        if project_id and len(result) == 1:
            return result[0]
        return {"projects": result}


# ---------------------------------------------------------------------------
# GetRecentActivityTool
# ---------------------------------------------------------------------------

class GetRecentActivityInput(BaseModel):
    limit: int = Field(default=10, description="Max number of activity entries to return")
    days_back: int = Field(default=30, description="How many days back to look for activity")
    project_id: Optional[int] = Field(
        default=None,
        description="Filter to a specific project. If omitted, returns activity across all client projects.",
    )


class GetRecentActivityTool(BaseTool):
    name: str = "get_recent_activity"
    description: str = """
    Get a chronological feed of recent status changes on the client's projects.

    Use this when a client asks:
    - "What's been happening on my projects?"
    - "Any updates recently?"
    - "What changed on project X?"

    Returns a list of status change events: project name, old status, new status,
    when it changed, and any comment. Does NOT expose internal task or assignee details.
    """
    args_schema: Type[BaseModel] = GetRecentActivityInput

    def _run(
        self,
        limit: int = 10,
        days_back: int = 30,
        project_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        user = get_acting_user()
        effective_user = (tenant_owner_for(user) or user) if (user and is_client(user)) else user

        since = timezone.now() - timedelta(days=days_back)

        qs = ProjectStatusTracking.objects.filter(
            is_active=True,
            created_at__gte=since,
        ).select_related("project", "created_by").order_by("-created_at")

        if effective_user and is_client(user):
            qs = qs.filter(project__client=effective_user)

        if project_id:
            qs = qs.filter(project_id=project_id)

        qs = qs[:limit]

        events = []
        for entry in qs:
            changed_by = None
            if entry.created_by:
                changed_by = getattr(entry.created_by, "name", None) or getattr(entry.created_by, "email", None)
            events.append({
                "project_id": entry.project_id,
                "project_code": entry.project.code,
                "project_name": entry.project.name,
                "old_status": entry.old_status,
                "new_status": entry.new_status,
                "comment": entry.comment or "",
                "changed_at": str(entry.created_at),
                "changed_by": changed_by,
            })

        return {
            "activity": events,
            "count": len(events),
            "days_back": days_back,
        }
