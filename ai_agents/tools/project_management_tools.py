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
from django.db.models import Q, F, ExpressionWrapper
from django.utils import timezone

from project.models import Project
from project.constants import ProjectStatusChoices, TaskStatusChoices
from ai_agents.tools._scope import (
    client_must,
    client_owns,
    scope_queryset_for_user,
)

# =============================================================================
# UNIFIED PROJECT DETAILS FORMATTER
# =============================================================================


def format_project_details(
    project: Project,
    detail_level: str = "minimal",
    include_context: bool = False,
) -> Dict[str, Any]:
    """
    Unified helper function to format project details consistently.

    Args:
        project: Project instance
        detail_level: "minimal" for search results, "full" for detailed views
        include_context: Whether to include _context_update for focus management

    Returns:
        Dict with standardized project details
    """
    # Base fields (always included)
    details = {
        "id": project.id,
        "name": project.name,
        "code": project.code,
        "status": project.status,
        "priority": project.priority,
    }

    # Minimal level: basic fields only (for search results)
    if detail_level == "minimal":
        details["task_count"] = project.tasks.count()
        if project.client:
            details["client"] = project.client.name
        return details

    # Full level: all fields + task summary
    details["status_display"] = project.get_status_display()

    # Client info
    if project.client:
        details["client"] = project.client.name
        details["client_id"] = project.client.id
        details["client_code"] = project.client.code

    # Work type
    if project.work_type:
        details["work_type"] = project.work_type.name

    # Dates
    if project.desired_due_date:
        details["due_date"] = str(project.desired_due_date)
    if project.est_end_date:
        details["est_end_date"] = str(project.est_end_date)
    if project.start_date:
        details["start_date"] = str(project.start_date)
    details["created_at"] = str(project.created_at.date())

    # Task summary
    all_tasks = project.tasks.all()
    main_tasks = all_tasks.filter(parent__isnull=True)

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

    details["task_summary"] = {
        "total": all_tasks.count(),
        "main_tasks": main_tasks.count(),
        "subtasks": all_tasks.count() - main_tasks.count(),
        "by_status": task_status,
    }

    # Context update for focus management
    if include_context:
        ctx = {
            "project": {
                "id": project.id,
                "name": project.name,
                "code": project.code,
                "status": project.status,
                "client_id": project.client_id if project.client else None,
            },
        }
        if project.client:
            ctx["client"] = {
                "id": project.client.id,
                "name": project.client.name,
                "code": project.client.code,
            }
        details["_context_update"] = ctx

    return details


# =============================================================================
# PROJECT SEARCH TOOLS (Minimal Details)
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
    Returns minimal project details for search results.
    Use get_project_details_by_id with project_id for full details when user asks for complete information.
    """

    name: str = "search_projects"
    description: str = """
    Search for projects by name, code, or client name.
    Returns concise list with minimal project details (max 5-10).
    For full project details, use get_project_details_by_id with the project_id.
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
        queryset = scope_queryset_for_user(queryset, client_path="client")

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
            projects.append(format_project_details(project, detail_level="minimal"))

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
            proj_obj = queryset.first()
            if proj_obj:
                ctx: Dict[str, Any] = {
                    "project": {
                        "id": proj_obj.id,
                        "name": proj_obj.name,
                        "code": proj_obj.code,
                        "status": proj_obj.status,
                    },
                }
                if proj_obj.client:
                    ctx["project"]["client_id"] = proj_obj.client_id
                    ctx["client"] = {
                        "id": proj_obj.client.id,
                        "name": proj_obj.client.name,
                        "code": proj_obj.client.code,
                    }
                result["_context_update"] = ctx

        return result


class SearchProjectByCodeInput(BaseModel):
    """Input schema for SearchProjectByCodeTool."""

    code: str = Field(description="Project short code (e.g., 'MCL', 'CB')")


class SearchProjectByCodeTool(BaseTool):
    """
    Search project by short code. Queries Project DB by code.
    Returns minimal details for search/disambiguation.
    Use get_project_details_by_id with project_id for full details when user asks for complete information.
    """

    name: str = "search_project_by_code"
    description: str = """
    Resolve project by short code. Queries database by project code.
    Use when user says a project code like 'MCL' or 'CB'.
    Returns: match_type (single/multiple/none), project or projects list with minimal details.
    For full project details, use get_project_details_by_id with the project_id.
    """
    args_schema: Type[BaseModel] = SearchProjectByCodeInput

    def _run(self, code: str) -> Dict[str, Any]:
        return self._search_sync(code)

    async def _arun(self, code: str) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(code)

    def _search_sync(self, code: str) -> Dict[str, Any]:
        normalized = (code or "").strip().upper()
        if not normalized:
            return {"match_type": "none", "code": code, "count": 0}

        qs = Project.objects.select_related("client", "work_type").filter(
            code__iexact=normalized
        )
        qs = scope_queryset_for_user(qs, client_path="client")
        count = qs.count()

        if count == 0:
            return {
                "match_type": "none",
                "code": normalized,
                "count": 0,
            }
        if count == 1:
            project = qs.first()
            if project:
                return self._format_single_match(project)

        # Multiple matches - return minimal details
        projects = []
        for p in qs[:10]:
            projects.append(format_project_details(p, detail_level="minimal"))
        return {
            "match_type": "multiple",
            "multiple_matches": True,
            "code": normalized,
            "count": count,
            "projects": projects,
        }

    def _format_single_match(self, project: Project) -> Dict[str, Any]:
        """Format single match with minimal details."""
        project_details = format_project_details(project, detail_level="minimal")

        result = {
            "match_type": "single",
            "count": 1,
            "project": project_details,
        }

        # Add context update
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


class GetClientProjectsInput(BaseModel):
    """Input schema for GetClientProjectsTool."""

    client_name: str = Field(description="Client name or email to search for")
    status_filter: Optional[str] = Field(default=None, description="Filter by status")
    limit: int = Field(default=5, description="Maximum results (default 5)")


class GetClientProjectsTool(BaseTool):
    """
    Get all projects for a specific client.
    Returns minimal project details for list view.
    Use get_project_details_by_id with project_id for full details of individual projects.
    """

    name: str = "get_client_projects"
    description: str = """
    Get projects for a specific client.
    Returns: Concise list with minimal project details (max 5-10).
    For full project details, use get_project_details_by_id with the project_id.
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
        """Execute client project lookup - returns minimal details."""
        queryset = Project.objects.select_related("client").filter(
            Q(client__name__icontains=client_name)
            | Q(client__email__icontains=client_name)
        )
        # CLIENT users: regardless of what name they typed, only their own
        # projects come back. This also handles the case where a CLIENT tries
        # to search another client by name — they get nothing.
        queryset = scope_queryset_for_user(queryset, client_path="client")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        projects = []
        for project in queryset.order_by("-created_at")[:limit]:
            projects.append(format_project_details(project, detail_level="minimal"))

        if not projects:
            return {
                "message": f"No projects found for client '{client_name}'",
                "count": 0,
            }

        result = {
            "client": client_name,
            "total_projects": total,
            "showing": len(projects),
            "projects": projects,
        }

        # Auto-set focus when exactly one project found
        if total == 1:
            proj = queryset.first()
            if proj:
                ctx: Dict[str, Any] = {
                    "project": {
                        "id": proj.id,
                        "name": proj.name,
                        "code": proj.code,
                        "status": proj.status,
                        "client_id": proj.client_id,
                        "client_name": proj.client.name if proj.client else None,
                    }
                }
                if proj.client:
                    ctx["client"] = {
                        "id": proj.client.id,
                        "name": proj.client.name,
                        "code": proj.client.code,
                    }
                result["_context_update"] = ctx

        return result


# =============================================================================
# PROJECT DETAIL TOOLS (Full Details)
# =============================================================================


class GetProjectDetailsByIdInput(BaseModel):
    """Input schema for GetProjectDetailsByIdTool."""

    project_id: int = Field(description="Project ID to get full details for")


class GetProjectDetailsByIdTool(BaseTool):
    """
    Get FULL project details by project ID.
    Use this when user explicitly asks for project details, complete information, or full project view.
    Returns comprehensive project information including task summary using the unified formatter.
    """

    name: str = "get_project_details_by_id"
    description: str = """
    Get FULL project details by project ID.
    Use when user asks for "project details", "full information", "complete details", or "show me everything about this project".
    Returns: Complete project information with task summary, dates, client info, and all fields using standardized format.
    """
    args_schema: Type[BaseModel] = GetProjectDetailsByIdInput

    def _run(self, project_id: int) -> Dict[str, Any]:
        return self._get_project_details_sync(project_id)

    async def _arun(self, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_project_details_sync)(project_id)

    def _get_project_details_sync(self, project_id: int) -> Dict[str, Any]:
        """Execute lookup - returns full details using unified formatter."""
        try:
            project = Project.objects.select_related("client", "work_type").get(
                id=project_id
            )
            # Ownership gate — CLIENT users can only see their own projects.
            # Message is intentionally identical to DoesNotExist so CLIENTs
            # can't probe for projects they don't own.
            if client_owns(project, client_path="client"):
                return {"error": f"Project with ID '{project_id}' not found"}
            return format_project_details(
                project, detail_level="full", include_context=True
            )
        except Project.DoesNotExist:
            return {"error": f"Project with ID '{project_id}' not found"}


# =============================================================================
# PROJECT STATISTICS TOOLS
# =============================================================================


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

        all_projects = scope_queryset_for_user(
            Project.objects.all(), client_path="client"
        )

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


# =============================================================================
# PROJECT CODE UPDATE TOOL
# =============================================================================


class UpdateProjectCodeInput(BaseModel):
    """Input schema for UpdateProjectCodeTool."""

    project_id: int = Field(description="Project ID to update")
    code: str = Field(description="New project code (e.g. 'MCL', 'CB')")


class UpdateProjectCodeTool(BaseTool):
    """
    Update a project's code field directly in the database.
    Use when user wants to set or change a project's short code.
    """

    name: str = "update_project_code"
    description: str = """
    Update a project's code field directly in the database.
    Use when user wants to set or change a project's short code (e.g. 'MCL', 'CB').
    Requires project_id and the new code value.
    """
    args_schema: Type[BaseModel] = UpdateProjectCodeInput

    def _run(self, project_id: int, code: str) -> Dict[str, Any]:
        denied = client_must()
        if denied:
            return {"error": denied, "success": False}

        normalized_code = (code or "").strip().upper()
        if not normalized_code:
            return {"error": "Code cannot be empty", "success": False}

        project = Project.objects.filter(id=project_id).first()
        if not project:
            return {"error": f"Project {project_id} not found", "success": False}

        project.code = normalized_code
        project.save(update_fields=["code"])
        return {
            "success": True,
            "project_id": project_id,
            "code": normalized_code,
        }

    async def _arun(self, project_id: int, code: str) -> Dict[str, Any]:
        return await sync_to_async(self._run)(project_id, code)


# =============================================================================
# PROJECT TIME TRACKING REPORT TOOLS
# =============================================================================


from django.db.models import Q, Sum, Value, FloatField
from django.db.models.functions import Round, Extract


class GetProjectTimeTrackingInput(BaseModel):
    """Input schema for GetProjectTimeTrackingTool."""

    project_id: Optional[int] = Field(
        default=None, description="Project ID to get time tracking for"
    )
    project_name: Optional[str] = Field(
        default=None, description="Project name to search for (partial match)"
    )
    from_date: Optional[str] = Field(
        default=None,
        description="Filter time tracking from this date (YYYY-MM-DD)",
    )
    to_date: Optional[str] = Field(
        default=None,
        description="Filter time tracking to this date (YYYY-MM-DD)",
    )
    limit: int = Field(default=50, description="Maximum number of projects to return")


class GetProjectTimeTrackingTool(BaseTool):
    """
    Get time tracking report for projects.
    Can query by project_id, project_name, or client_id.
    Returns tracked hours per project with client information.
    """

    name: str = "get_project_time_tracking"
    description: str = """
    Get time tracking report for projects.
    Use this to answer questions about how many hours are tracked on projects.
    Supports filtering by:
    - project_id: Get report for a specific project
    - project_name: Search projects by name and get their time tracking
    - client_id: Get all projects time tracking for a specific client
    - from_date/to_date: Filter by date range
    Returns: List of projects with id, name, client_id, client_name, and tracked_hr.
    """
    args_schema: Type[BaseModel] = GetProjectTimeTrackingInput

    def _run(
        self,
        project_id: Optional[int] = None,
        project_name: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        return self._get_tracking_sync(project_id, project_name, from_date, to_date, limit)

    async def _arun(
        self,
        project_id: Optional[int] = None,
        project_name: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_tracking_sync)(
            project_id, project_name, from_date, to_date, limit
        )

    def _get_tracking_sync(
        self,
        project_id: Optional[int] = None,
        project_name: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Execute the time tracking report query."""
        from datetime import timedelta

        q = Q()
        q_timer_date_range = Q()

        if project_id:
            q = Q(id=project_id)
        if project_name:
            q = Q(name__icontains=project_name)

        # Parse dates
        if from_date:
            try:
                from_date_parsed = timezone.datetime.strptime(
                    from_date, "%Y-%m-%d"
                ).date()
                q_timer_date_range &= Q(
                    tasks__user_time_trackers__date__gte=from_date_parsed
                )
            except ValueError:
                pass

        if to_date:
            try:
                to_date_parsed = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
                q_timer_date_range &= Q(
                    tasks__user_time_trackers__date__lte=to_date_parsed
                )
            except ValueError:
                pass

        qs = (
            Project.objects.filter(q)
            .alias(
                tasks_tracked_duration=Sum(
                    "tasks__user_time_trackers__total_duration",
                    filter=q_timer_date_range,
                    default=timedelta(),
                )
            )
            .annotate(
                tracked_hr=Round(
                    ExpressionWrapper(
                        Extract("tasks_tracked_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                client_name=F("client__name"),
            )
            .values("id", "name", "client_id", "client_name", "tracked_hr")
        ).order_by("-tracked_hr", "name")

        # Apply user scoping
        qs = scope_queryset_for_user(qs, client_path="client")

        total = qs.count()
        results = list(qs[:limit])

        if not results:
            return {
                "message": "No time tracking data found for the given criteria",
                "count": 0,
                "projects": [],
            }

        return {
            "total_projects": total,
            "showing": len(results),
            "filters": {
                "project_id": project_id,
                "project_name": project_name,
                "from_date": from_date,
                "to_date": to_date,
            },
            "projects": results,
        }


class GetClientTimeTrackingInput(BaseModel):
    """Input schema for GetClientTimeTrackingTool."""

    client_id: int = Field(description="Client ID to get all projects time tracking for")
    from_date: Optional[str] = Field(
        default=None,
        description="Filter time tracking from this date (YYYY-MM-DD)",
    )
    to_date: Optional[str] = Field(
        default=None,
        description="Filter time tracking to this date (YYYY-MM-DD)",
    )
    limit: int = Field(default=50, description="Maximum number of projects to return")


class GetClientTimeTrackingTool(BaseTool):
    """
    Get time tracking report for all projects of a specific client.
    Use this when user asks for "all projects time tracking for client X" or similar.
    """

    name: str = "get_client_time_tracking"
    description: str = """
    Get time tracking report for all projects of a specific client.
    Use when user asks for "client's projects time tracking", "all hours for [client name]", or "show me time tracked for [client]".
    Supports date range filtering with from_date and to_date.
    Returns: List of projects with id, name, client_id, client_name, and tracked_hr.
    """
    args_schema: Type[BaseModel] = GetClientTimeTrackingInput

    def _run(
        self,
        client_id: int,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        return self._get_client_tracking_sync(client_id, from_date, to_date, limit)

    async def _arun(
        self,
        client_id: int,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_client_tracking_sync)(
            client_id, from_date, to_date, limit
        )

    def _get_client_tracking_sync(
        self,
        client_id: int,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Execute client time tracking report query."""
        from datetime import timedelta
        from user.models import User
        from user.constants import UserRoleChoices

        # Verify client exists
        try:
            client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
            client_name = client.name
        except User.DoesNotExist:
            return {"error": f"Client with ID {client_id} not found"}

        q = Q(client_id=client_id)
        q_timer_date_range = Q()

        if from_date:
            try:
                from_date_parsed = timezone.datetime.strptime(
                    from_date, "%Y-%m-%d"
                ).date()
                q_timer_date_range &= Q(
                    tasks__user_time_trackers__date__gte=from_date_parsed
                )
            except ValueError:
                pass

        if to_date:
            try:
                to_date_parsed = timezone.datetime.strptime(to_date, "%Y-%m-%d").date()
                q_timer_date_range &= Q(
                    tasks__user_time_trackers__date__lte=to_date_parsed
                )
            except ValueError:
                pass

        qs = (
            Project.objects.filter(q)
            .alias(
                tasks_tracked_duration=Sum(
                    "tasks__user_time_trackers__total_duration",
                    filter=q_timer_date_range,
                    default=timedelta(),
                )
            )
            .annotate(
                tracked_hr=Round(
                    ExpressionWrapper(
                        Extract("tasks_tracked_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
                client_name=F("client__name"),
            )
            .values("id", "name", "client_id", "client_name", "tracked_hr")
        ).order_by("-tracked_hr", "name")

        total = qs.count()
        results = list(qs[:limit])

        # Calculate total hours
        total_hours = sum(p["tracked_hr"] or 0 for p in results)

        if not results:
            return {
                "client_id": client_id,
                "client_name": client_name,
                "message": "No time tracking data found for this client",
                "total_projects": 0,
                "total_hours": 0,
                "projects": [],
            }

        return {
            "client_id": client_id,
            "client_name": client_name,
            "total_projects": total,
            "total_hours": round(total_hours, 2),
            "showing": len(results),
            "filters": {
                "from_date": from_date,
                "to_date": to_date,
            },
            "projects": results,
        }
