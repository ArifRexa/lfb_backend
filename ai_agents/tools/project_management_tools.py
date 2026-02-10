"""
Enhanced Project Management Tools for AI Agents.

Provides comprehensive tools for:
- Searching projects by name, code, client
- Getting project statistics
- Finding tasks by various criteria
- Task statistics and analytics
"""

from typing import Any, Dict, Optional, Type
from datetime import timedelta
from asgiref.sync import sync_to_async
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from django.db.models import Q
from django.utils import timezone

from project.models import Project, Task
from project.constants import ProjectStatusChoices, TaskStatusChoices


# =============================================================================
# PROJECT SEARCH & QUERY TOOLS
# =============================================================================


class SearchProjectsInput(BaseModel):
    """Input schema for SearchProjectsTool."""

    query: str = Field(
        description="Search query - can be project name, code, or client name"
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter by status: pending, owner_approved, in_progress, review, revision, approved, completed, cancelled",
    )
    limit: int = Field(default=5, description="Maximum results to return (default 5)")


class SearchProjectsTool(BaseTool):
    """
    Search for projects by name, code, or client name.
    Use this to find specific projects when user mentions project name or code.
    """

    name: str = "search_projects"
    description: str = """
    Search for projects by name, code, or client name.
    Returns concise list of matching projects (max 5-10).
    """
    args_schema: Type[BaseModel] = SearchProjectsInput

    def _run(
        self, query: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        return self._search_projects_sync(query, status_filter, min(limit, 10))

    async def _arun(
        self, query: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        return await sync_to_async(self._search_projects_sync)(
            query, status_filter, min(limit, 10)
        )

    def _search_projects_sync(
        self, query: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        """Execute search - concise results."""
        queryset = Project.objects.select_related("client", "work_type")

        # Build search query
        search_q = (
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(client__name__icontains=query)
        )
        queryset = queryset.filter(search_q)

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        projects = []
        for project in queryset.order_by("-created_at")[:limit]:
            projects.append(
                {
                    "id": project.id,
                    "name": project.name[:50],
                    "code": project.code,
                    "status": project.status,
                    "client": project.client.name[:30] if project.client else None,
                    "priority": project.priority,
                    "task_count": project.tasks.count(),
                }
            )

        if not projects:
            return {"message": f"No projects found matching '{query}'", "count": 0}

        result = {
            "query": query,
            "total_matches": total,
            "showing": len(projects),
            "projects": projects,
        }

        # Auto-set focus when exactly one match
        if total == 1:
            p = projects[0]
            ctx: Dict[str, Any] = {
                "project": {
                    "id": p["id"],
                    "name": p["name"],
                    "code": p["code"],
                    "status": p.get("status"),
                },
            }
            # Resolve client from the project queryset
            proj_obj = queryset.first()
            if proj_obj and proj_obj.client:
                ctx["project"]["client_id"] = proj_obj.client_id
                ctx["client"] = {
                    "id": proj_obj.client.id,
                    "name": proj_obj.client.name,
                    "code": proj_obj.client.code,
                }
            result["_context_update"] = ctx

        return result


class GetProjectByCodeInput(BaseModel):
    """Input schema for GetProjectByCodeTool."""

    code: str = Field(description="Project code (e.g., 'PRJ001', 'C001')")


class GetProjectByCodeTool(BaseTool):
    """
    Get project details by project code.
    Use this when user provides a specific project code.
    """

    name: str = "get_project_by_code"
    description: str = """
    Get project information by its code (e.g., 'PRJ001', 'C001').
    Returns: Project details with task summary (not full task list).
    """
    args_schema: Type[BaseModel] = GetProjectByCodeInput

    def _run(self, code: str) -> Dict[str, Any]:
        return self._get_project_sync(code)

    async def _arun(self, code: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_project_sync)(code)

    def _get_project_sync(self, code: str) -> Dict[str, Any]:
        """Execute lookup - concise result."""
        try:
            project = Project.objects.select_related("client", "work_type").get(
                code__iexact=code
            )

            # Get task counts only (not full tasks)
            all_tasks = project.tasks.all()
            main_tasks = all_tasks.filter(parent__isnull=True)

            # Status counts
            task_status = {}
            for status in [
                TaskStatusChoices.PENDING,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.COMPLETED,
                TaskStatusChoices.AWAITING_APPROVAL,
            ]:
                count = main_tasks.filter(status=status).count()
                if count > 0:
                    task_status[status] = count

            result = {
                "id": project.id,
                "name": project.name,
                "code": project.code,
                "status": project.status,
                "status_display": project.get_status_display(),
                "client": project.client.name if project.client else None,
                "work_type": project.work_type.name if project.work_type else None,
                "priority": project.priority,
                "due_date": str(project.desired_due_date)
                if project.desired_due_date
                else None,
                "task_summary": {
                    "total": all_tasks.count(),
                    "main_tasks": main_tasks.count(),
                    "subtasks": all_tasks.count() - main_tasks.count(),
                    "by_status": task_status,
                },
                "created_at": str(project.created_at.date()),
            }

            # Set focus context
            ctx = {
                "project": {
                    "id": project.id,
                    "name": project.name,
                    "code": project.code,
                    "status": project.status,
                    "client_id": project.client_id,
                },
            }
            if project.client:
                ctx["client"] = {
                    "id": project.client.id,
                    "name": project.client.name,
                    "code": project.client.code,
                }
            result["_context_update"] = ctx
            return result

        except Project.DoesNotExist:
            return {"error": f"Project with code '{code}' not found"}


class GetProjectStatsInput(BaseModel):
    """Input schema for GetProjectStatsTool."""

    days: int = Field(
        default=30, description="Number of days to look back for statistics"
    )


class GetProjectStatsTool(BaseTool):
    """
    Get overall project statistics and analytics.
    Use this to provide project overview and metrics.
    """

    name: str = "get_project_stats"
    description: str = """
    Get project statistics - total counts, status breakdown, alerts.
    Returns concise summary, not project lists.
    """
    args_schema: Type[BaseModel] = GetProjectStatsInput

    def _run(self, days: int = 30) -> Dict[str, Any]:
        return self._get_stats_sync(days)

    async def _arun(self, days: int = 30) -> Dict[str, Any]:
        return await sync_to_async(self._get_stats_sync)(days)

    def _get_stats_sync(self, days: int = 30) -> Dict[str, Any]:
        """Execute stats gathering - concise."""
        cutoff_date = timezone.now() - timedelta(days=days)
        today = timezone.now().date()

        all_projects = Project.objects.all()

        # Status counts (only non-zero)
        status_counts = {}
        for status, label in ProjectStatusChoices.choices:
            if status == ProjectStatusChoices.ARCHIVED:
                continue
            count = all_projects.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        # Key metrics only
        active = all_projects.exclude(
            status__in=[
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.CANCELLED,
                ProjectStatusChoices.ARCHIVED,
            ]
        ).count()

        needs_attention = all_projects.filter(
            status__in=[
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.REVISION,
            ]
        ).count()

        overdue = all_projects.filter(
            est_end_date__lt=today,
            status__in=[
                ProjectStatusChoices.PENDING,
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
        ).count()

        return {
            "total": all_projects.count(),
            "active": active,
            "by_status": status_counts,
            "needs_attention": needs_attention,
            "overdue": overdue,
            "new_last_30_days": all_projects.filter(
                created_at__gte=cutoff_date
            ).count(),
        }


class GetClientProjectsInput(BaseModel):
    """Input schema for GetClientProjectsTool."""

    client_name: str = Field(description="Client name or email to search for")
    status_filter: Optional[str] = Field(default=None, description="Filter by status")
    limit: int = Field(default=5, description="Maximum results (default 5)")


class GetClientProjectsTool(BaseTool):
    """
    Get all projects for a specific client.
    Use this when user asks about projects for a particular client.
    """

    name: str = "get_client_projects"
    description: str = """
    Get projects for a specific client.
    Returns: Concise list of projects (max 5-10).
    """
    args_schema: Type[BaseModel] = GetClientProjectsInput

    def _run(
        self, client_name: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        return self._get_client_projects_sync(
            client_name, status_filter, min(limit, 10)
        )

    async def _arun(
        self, client_name: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_client_projects_sync)(
            client_name, status_filter, min(limit, 10)
        )

    def _get_client_projects_sync(
        self, client_name: str, status_filter: Optional[str] = None, limit: int = 5
    ) -> Dict[str, Any]:
        """Execute client project lookup - concise."""
        queryset = Project.objects.select_related("client").filter(
            Q(client__name__icontains=client_name)
            | Q(client__email__icontains=client_name)
        )

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        projects = []
        for project in queryset.order_by("-created_at")[:limit]:
            projects.append(
                {
                    "id": project.id,
                    "name": project.name[:40],
                    "code": project.code,
                    "status": project.status,
                    "priority": project.priority,
                    "task_count": project.tasks.count(),
                }
            )

        if not projects:
            return {
                "message": f"No projects found for client '{client_name}'",
                "count": 0,
            }

        return {
            "client": client_name,
            "total_projects": total,
            "showing": len(projects),
            "projects": projects,
        }
