"""
Enhanced Project Management Tools for AI Agents.

Provides comprehensive tools for:
- Searching projects by name, code, client
- Getting project statistics
- Finding tasks by various criteria
- Task statistics and analytics
"""

from typing import Any, Dict, List, Optional, Type
from datetime import datetime, timedelta
from asgiref.sync import sync_to_async
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from django.db.models import Count, Q, Sum, Avg
from django.db.models.functions import Coalesce
from django.utils import timezone

from project.models import Project, Task
from project.constants import ProjectStatusChoices, TaskStatusChoices
from ai_agents.utils import clean_html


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
            projects.append({
                "id": project.id,
                "name": project.name[:50],
                "code": project.code,
                "status": project.status,
                "client": project.client.name[:30] if project.client else None,
                "priority": project.priority,
                "task_count": project.tasks.count(),
            })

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
                    "id": p["id"], "name": p["name"], "code": p["code"],
                    "status": p.get("status"),
                },
            }
            # Resolve client from the project queryset
            proj_obj = queryset.first()
            if proj_obj and proj_obj.client:
                ctx["project"]["client_id"] = proj_obj.client_id
                ctx["client"] = {
                    "id": proj_obj.client.id, "name": proj_obj.client.name,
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
            project = Project.objects.select_related(
                "client", "work_type"
            ).get(code__iexact=code)

            # Get task counts only (not full tasks)
            all_tasks = project.tasks.all()
            main_tasks = all_tasks.filter(parent__isnull=True)

            # Status counts
            task_status = {}
            for status in [TaskStatusChoices.PENDING, TaskStatusChoices.IN_PROGRESS,
                           TaskStatusChoices.COMPLETED, TaskStatusChoices.AWAITING_APPROVAL]:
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
                "due_date": str(project.desired_due_date) if project.desired_due_date else None,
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
                    "id": project.id, "name": project.name, "code": project.code,
                    "status": project.status, "client_id": project.client_id,
                },
            }
            if project.client:
                ctx["client"] = {
                    "id": project.client.id, "name": project.client.name,
                    "code": project.client.code,
                }
            result["_context_update"] = ctx
            return result

        except Project.DoesNotExist:
            return {"error": f"Project with code '{code}' not found"}


class GetProjectStatsInput(BaseModel):
    """Input schema for GetProjectStatsTool."""

    days: int = Field(
        default=30,
        description="Number of days to look back for statistics"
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
            status__in=[ProjectStatusChoices.COMPLETED, ProjectStatusChoices.CANCELLED, ProjectStatusChoices.ARCHIVED]
        ).count()

        needs_attention = all_projects.filter(
            status__in=[ProjectStatusChoices.PENDING, ProjectStatusChoices.REVIEW, ProjectStatusChoices.REVISION]
        ).count()

        overdue = all_projects.filter(
            est_end_date__lt=today,
            status__in=[ProjectStatusChoices.PENDING, ProjectStatusChoices.APPROVED_BY_OWNER,
                        ProjectStatusChoices.IN_PROGRESS, ProjectStatusChoices.REVIEW]
        ).count()

        return {
            "total": all_projects.count(),
            "active": active,
            "by_status": status_counts,
            "needs_attention": needs_attention,
            "overdue": overdue,
            "new_last_30_days": all_projects.filter(created_at__gte=cutoff_date).count(),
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
        return self._get_client_projects_sync(client_name, status_filter, min(limit, 10))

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
            Q(client__name__icontains=client_name) | Q(client__email__icontains=client_name)
        )

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        projects = []
        for project in queryset.order_by("-created_at")[:limit]:
            projects.append({
                "id": project.id,
                "name": project.name[:40],
                "code": project.code,
                "status": project.status,
                "priority": project.priority,
                "task_count": project.tasks.count(),
            })

        if not projects:
            return {"message": f"No projects found for client '{client_name}'", "count": 0}

        return {
            "client": client_name,
            "total_projects": total,
            "showing": len(projects),
            "projects": projects,
        }


# =============================================================================
# TASK SEARCH & QUERY TOOLS
# =============================================================================


class SearchTasksInput(BaseModel):
    """Input schema for SearchTasksTool."""

    query: str = Field(
        description="Search query - can be task name, project name, or project code"
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter by status: awaiting_approval, pending, in_progress, paused, completed, etc.",
    )
    limit: int = Field(default=10, description="Maximum results to return (default 10, max 20)")


class SearchTasksTool(BaseTool):
    """
    Search for tasks by name, project name, or project code.
    Use this to find specific tasks across all projects.
    """

    name: str = "search_tasks"
    description: str = """
    Search for tasks by name, project name, or project code.
    Returns a limited list of matching tasks (max 10-20).
    Use specific filters to narrow results.
    """
    args_schema: Type[BaseModel] = SearchTasksInput

    def _run(
        self, query: str, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return self._search_tasks_sync(query, status_filter, min(limit, 20))

    async def _arun(
        self, query: str, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return await sync_to_async(self._search_tasks_sync)(query, status_filter, min(limit, 20))

    def _search_tasks_sync(
        self, query: str, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        """Execute task search - returns concise results."""
        queryset = Task.objects.select_related("project", "assignee").filter(
            parent__isnull=True  # Only parent tasks
        )

        # Build search query
        search_q = (
            Q(name__icontains=query)
            | Q(project__name__icontains=query)
            | Q(project__code__icontains=query)
        )
        queryset = queryset.filter(search_q)

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total_count = queryset.count()

        tasks = []
        for task in queryset.order_by("-created_at")[:limit]:
            tasks.append({
                "id": task.id,
                "name": task.name[:60],  # Truncate
                "status": task.status,
                "priority": task.priority,
                "project_name": task.project.name[:30] if task.project else None,
                "project_code": task.project.code if task.project else None,
                "assignee": task.assignee.name if task.assignee else None,
            })

        if not tasks:
            return {"message": f"No tasks found matching '{query}'", "count": 0}

        return {
            "query": query,
            "total_matches": total_count,
            "showing": len(tasks),
            "tasks": tasks,
        }


class GetTasksByProjectInput(BaseModel):
    """Input schema for GetTasksByProjectTool."""

    project_identifier: str = Field(
        description="Project ID, code, or name to find tasks for"
    )
    status_filter: Optional[str] = Field(default=None, description="Filter by task status")
    include_subtasks: bool = Field(default=False, description="Include subtasks in results")
    limit: int = Field(default=10, description="Maximum number of tasks to return (default 10)")


class GetTasksByProjectTool(BaseTool):
    """
    Get tasks for a specific project with summary statistics.
    Use this when user asks about tasks for a particular project.
    """

    name: str = "get_tasks_by_project"
    description: str = """
    Get task SUMMARY for a specific project by ID, code, or name.
    Returns: Task count summary by status, plus a sample of recent tasks (max 10).
    For detailed task lists, use search_tasks with specific filters.
    """
    args_schema: Type[BaseModel] = GetTasksByProjectInput

    def _run(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._get_tasks_sync(project_identifier, status_filter, include_subtasks, limit)

    async def _arun(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_tasks_sync)(
            project_identifier, status_filter, include_subtasks, limit
        )

    def _get_tasks_sync(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """Execute task lookup - returns summary + limited sample."""
        # Find project by ID, code, or name
        project = None

        # Try as ID first
        if project_identifier.isdigit():
            project = Project.objects.filter(id=int(project_identifier)).first()

        # Try as code
        if not project:
            project = Project.objects.filter(code__iexact=project_identifier).first()

        # Try as name (partial match)
        if not project:
            project = Project.objects.filter(name__icontains=project_identifier).first()

        if not project:
            return {"error": f"Project not found with identifier: {project_identifier}"}

        # Get all tasks for counting
        all_tasks = Task.objects.filter(project=project)
        main_tasks = all_tasks.filter(parent__isnull=True)
        subtasks = all_tasks.filter(parent__isnull=False)

        # Build status summary for main tasks
        status_summary = {}
        for status, label in TaskStatusChoices.choices:
            if status == TaskStatusChoices.ARCHIVED:
                continue
            count = main_tasks.filter(status=status).count()
            if count > 0:
                status_summary[label] = count

        # Get limited sample of tasks
        queryset = main_tasks if not include_subtasks else all_tasks
        queryset = queryset.select_related("assignee")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Only get limited sample
        sample_tasks = []
        for task in queryset.order_by("-created_at")[:limit]:
            sample_tasks.append({
                "id": task.id,
                "name": task.name[:50],  # Truncate name
                "status": task.status,
                "priority": task.priority,
                "assignee": task.assignee.name if task.assignee else None,
            })

        return {
            "project": {
                "id": project.id,
                "name": project.name,
                "code": project.code,
            },
            "summary": {
                "total_tasks": all_tasks.count(),
                "main_tasks": main_tasks.count(),
                "subtasks": subtasks.count(),
                "status_breakdown": status_summary,
            },
            "sample_tasks": sample_tasks,
            "note": f"Showing {len(sample_tasks)} of {main_tasks.count()} main tasks. Use search_tasks for specific queries.",
        }


class GetTaskStatsInput(BaseModel):
    """Input schema for GetTaskStatsTool."""

    project_id: Optional[int] = Field(
        default=None,
        description="Optional project ID to get stats for specific project"
    )


class GetTaskStatsTool(BaseTool):
    """
    Get task statistics and analytics.
    Use this to provide task overview and metrics.
    """

    name: str = "get_task_stats"
    description: str = """
    Get task statistics - total counts, status breakdown, alerts.
    Can filter by project_id. Returns concise summary only.
    """
    args_schema: Type[BaseModel] = GetTaskStatsInput

    def _run(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_stats_sync(project_id)

    async def _arun(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_stats_sync)(project_id)

    def _get_stats_sync(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        """Execute stats gathering - concise."""
        now = timezone.now()

        # Base queryset - main tasks only
        base_query = Task.objects.filter(parent__isnull=True)
        if project_id:
            base_query = base_query.filter(project_id=project_id)

        all_tasks = base_query

        # Status counts (non-zero only)
        status_counts = {}
        for status, label in TaskStatusChoices.choices:
            if status == TaskStatusChoices.ARCHIVED:
                continue
            count = all_tasks.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        # Key metrics
        active = all_tasks.filter(
            status__in=[TaskStatusChoices.PENDING, TaskStatusChoices.IN_PROGRESS, TaskStatusChoices.PAUSED]
        ).count()

        needs_attention = all_tasks.filter(
            status__in=[TaskStatusChoices.AWAITING_APPROVAL, TaskStatusChoices.BLOCKED, TaskStatusChoices.REVISIONS_REQUIRED]
        ).count()

        overdue = all_tasks.filter(
            due_at__lt=now,
            status__in=[TaskStatusChoices.PENDING, TaskStatusChoices.IN_PROGRESS, TaskStatusChoices.PAUSED]
        ).count()

        unassigned = all_tasks.filter(
            assignee__isnull=True,
            status__in=[TaskStatusChoices.PENDING, TaskStatusChoices.AWAITING_APPROVAL]
        ).count()

        result = {
            "total": all_tasks.count(),
            "active": active,
            "by_status": status_counts,
            "needs_attention": needs_attention,
            "overdue": overdue,
            "unassigned": unassigned,
        }

        if project_id:
            try:
                project = Project.objects.get(id=project_id)
                result["project"] = {"name": project.name, "code": project.code}
            except Project.DoesNotExist:
                pass

        return result


class GetMyTasksInput(BaseModel):
    """Input schema for GetMyTasksTool."""

    status_filter: Optional[str] = Field(
        default=None,
        description="Filter by status"
    )
    limit: int = Field(default=10, description="Maximum results (default 10)")


class GetPendingTasksTool(BaseTool):
    """
    Get tasks that need attention (pending, blocked, needs review).
    Use this when user asks about tasks that need action.
    """

    name: str = "get_pending_tasks"
    description: str = """
    Get summary of tasks needing attention - pending, awaiting approval, blocked.
    Returns: Count by status and a sample list (max 10 tasks).
    """
    args_schema: Type[BaseModel] = GetMyTasksInput

    def _run(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return self._get_pending_sync(status_filter, min(limit, 15))

    async def _arun(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_pending_sync)(status_filter, min(limit, 15))

    def _get_pending_sync(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        """Get pending tasks - concise summary."""
        attention_statuses = [
            TaskStatusChoices.AWAITING_APPROVAL,
            TaskStatusChoices.PENDING,
            TaskStatusChoices.BLOCKED,
            TaskStatusChoices.REVISIONS_REQUIRED,
        ]

        base_query = Task.objects.filter(
            parent__isnull=True,
            status__in=attention_statuses
        )

        # Get counts by status
        status_counts = {}
        for status in attention_statuses:
            count = base_query.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        queryset = base_query.select_related("project", "assignee")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        tasks = []
        for task in queryset.order_by("priority", "created_at")[:limit]:
            tasks.append({
                "id": task.id,
                "name": task.name[:50],
                "status": task.status,
                "priority": task.priority,
                "project_code": task.project.code if task.project else None,
                "assignee": task.assignee.name if task.assignee else "Unassigned",
            })

        return {
            "total_needing_attention": total,
            "by_status": status_counts,
            "sample_tasks": tasks,
            "showing": len(tasks),
        }


class GetOverdueTasksInput(BaseModel):
    """Input schema for GetOverdueTasksTool."""

    limit: int = Field(default=10, description="Maximum results (default 10)")


class GetOverdueTasksTool(BaseTool):
    """
    Get overdue tasks (past due date and not completed).
    Use this when user asks about overdue or late tasks.
    """

    name: str = "get_overdue_tasks"
    description: str = """
    Get summary of overdue tasks (past due date, not completed).
    Returns: Total count and a sample list (max 10 tasks).
    """
    args_schema: Type[BaseModel] = GetOverdueTasksInput

    def _run(self, limit: int = 10) -> Dict[str, Any]:
        return self._get_overdue_sync(min(limit, 15))

    async def _arun(self, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._get_overdue_sync)(min(limit, 15))

    def _get_overdue_sync(self, limit: int = 10) -> Dict[str, Any]:
        """Get overdue tasks - concise summary."""
        now = timezone.now()

        active_statuses = [
            TaskStatusChoices.PENDING,
            TaskStatusChoices.IN_PROGRESS,
            TaskStatusChoices.PAUSED,
            TaskStatusChoices.BLOCKED,
            TaskStatusChoices.SUBMITTED,
            TaskStatusChoices.REVIEW,
        ]

        queryset = Task.objects.filter(
            parent__isnull=True,
            due_at__lt=now,
            status__in=active_statuses
        )

        total_overdue = queryset.count()

        tasks = []
        for task in queryset.select_related("project", "assignee").order_by("due_at")[:limit]:
            days_overdue = (now - task.due_at).days if task.due_at else 0
            tasks.append({
                "id": task.id,
                "name": task.name[:50],
                "status": task.status,
                "days_overdue": days_overdue,
                "project_code": task.project.code if task.project else None,
                "assignee": task.assignee.name if task.assignee else "Unassigned",
            })

        return {
            "total_overdue": total_overdue,
            "sample_tasks": tasks,
            "showing": len(tasks),
        }
