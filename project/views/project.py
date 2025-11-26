import tempfile
from pathlib import Path

from django.db.models import Q, Count, FilteredRelation, Value
from django.db.models.functions import JSONObject
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import decorators, response, status


from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from ai_agents.agents import generate_tasks_for_project
from project.constants import TaskStatusChoices
from project.filters import ProjectFilterSet, ProjectProposalFilterSet
from project.models import (
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectMerchItem,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
)

from project.serializers import (
    MerchandiseOrderSerializer,
    ProjectAssetSerializer,
    ProjectCalendarSerializer,
    ProjectMiniSerializer,
    ProjectProposalSerializer,
    ProjectSerializer,
    ProjectStatusTrackingSerializer,
    ProjectStatusUpdateSerializer,
    TaskSerializer,
)
from project.serializers.project import ProjectMerchItemSerializer
from user.constants import UserRoleChoices
from project.views.task import role_audience_lookups as tasks_role_audience_lookups


def tasks_filtered_for_user(user):
    role_audience_lookups = {
        UserRoleChoices.PROJECT_MANAGER: Q(tasks__assignee=user)
        | Q(tasks__assigned_by=user)
        | Q(tasks__assignee__isnull=True)
        | Q(tasks__assigned_by__isnull=True),
        UserRoleChoices.DESIGN_LEAD: Q(tasks__assignee=user)
        | Q(tasks__assigned_by=user)
        | Q(tasks__assignee__superior=user)
        | Q(tasks__parent__assignee=user),
        UserRoleChoices.PRODUCTION_LEAD: Q(tasks__assignee=user)
        | Q(tasks__assigned_by=user)
        | Q(tasks__assignee__superior=user)
        | Q(tasks__parent__assignee=user),
        UserRoleChoices.JR_DESIGNER: Q(tasks__assignee=user),
        UserRoleChoices.JR_PRODUCTION: Q(tasks__assignee=user),
    }

    return role_audience_lookups.get(user.role, Q())


# Create your views here.
class ProjectViewSet(BaseModelViewSet):
    queryset = (
        Project.objects.select_related(
            "client",
        )
        .prefetch_related("proposal", "tasks")
        .all()
    )
    serializer_class = ProjectSerializer
    filterset_class = ProjectFilterSet
    action_serializers = {
        "generate_tasks": None,
        "update_status": ProjectStatusUpdateSerializer,
        "get_and_create_files": ProjectAssetSerializer,
        "calendar": ProjectCalendarSerializer,
        "merch_items": ProjectMerchItemSerializer,
        "list_mini": ProjectMiniSerializer,
    }

    audience_lookups: dict[UserRoleChoices, AudienceFilterFn | str] = {
        UserRoleChoices.CLIENT: "client",
        # UserRoleChoices.PROJECT_MANAGER: lambda user: ,
        # UserRoleChoices.DESIGN_LEAD:
        # UserRoleChoices.PRODUCTION_LEAD:
        # UserRoleChoices.JR_DESIGNER:
        # UserRoleChoices.JR_PRODUCTION:
    }

    def get_queryset(self):
        qs = super().get_queryset()
        request = self.request
        count_action_required_annotations_for_role = {
            UserRoleChoices.CLIENT: Count(
                "tasks",
                filter=Q(
                    tasks__status=TaskStatusChoices.REVIEW, tasks__parent__isnull=True
                ),
                distinct=True,
            )  # TODO: for each role, add a filter to count the number of tasks with status 'review' for that role
        }  # add a flag to indicate that the user has action required tasks

        qs = qs.alias(
            main_tasks=FilteredRelation(
                relation_name="tasks",
                condition=tasks_filtered_for_user(self.request.user)
                & (
                    Q(tasks__parent__isnull=True)
                    | Q(tasks__parent_version__isnull=True)
                ),
            )
        ).annotate(
            task_summary=JSONObject(
                count_total=Count("main_tasks"),
                count_todo=Count(
                    "main_tasks",
                    filter=Q(
                        main_tasks__status__in=[
                            TaskStatusChoices.PENDING,
                            TaskStatusChoices.AWAITING_APPROVAL,
                        ]
                    ),
                ),
                count_ongoing=Count(
                    "main_tasks",
                    filter=Q(
                        main_tasks__status__in=[
                            TaskStatusChoices.IN_PROGRESS,
                            TaskStatusChoices.REVIEW,
                        ]
                    ),
                ),
                count_completed=Count(
                    "main_tasks",
                    filter=Q(main_tasks__status__in=[TaskStatusChoices.COMPLETED]),
                ),
            )
        )

        return qs.annotate(
            count_action_required=count_action_required_annotations_for_role.get(
                request.user.role, Value(0)
            )
        )

    @decorators.action(detail=True, url_path="generate-tasks")
    def generate_tasks(self, request, pk=None):
        """
        Generate AI-powered tasks for a given project.

        Uses an AI agent that acts as a Product Manager to analyze the project
        and break it down into actionable tasks based on project type, complexity,
        and requirements.

        Returns:
            - success: Whether task generation succeeded
            - tasks: List of generated tasks
            - agent_summary: Summary from the AI agent
            - metrics: Task generation metrics (count, IDs, etc.)
        """
        project = self.get_object()

        # Run the AI agent to generate tasks
        result = generate_tasks_for_project(project.id)

        if not result.get("success"):
            return response.Response(
                {
                    "success": False,
                    "error": result.get("error", "Failed to generate tasks"),
                    "details": result.get("traceback", ""),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        tasks = Task.objects.all().select_related("project", "assignee")

        # Serialize and paginate
        page = self.paginate_queryset(tasks)
        serializer = TaskSerializer(page, many=True)

        # Build enhanced response
        response_data = serializer.data

        # Add metadata about the generation process
        if not page:
            # If not paginated, return all data with metadata
            return response.Response(
                {
                    "success": True,
                    "tasks": response_data,
                    "agent_summary": result.get("output", ""),
                    "metrics": result.get("metrics", {}),
                }
            )

        # If paginated, use standard pagination response but add extra fields
        paginated_response = self.get_paginated_response(response_data)
        paginated_response.data["success"] = True
        paginated_response.data["agent_summary"] = result.get("output", "")
        paginated_response.data["metrics"] = result.get("metrics", {})

        return paginated_response

    @decorators.action(detail=True, url_path="assets")
    def get_assets(self, request, pk=None):
        assets = self.get_object().assets.all()
        page = self.paginate_queryset(assets)
        serializer = AssetSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["patch"], detail=True, url_path="update-status")
    def update_status(self, request, pk, **kwargs):
        serializer = self.get_serializer(instance=self.get_object(), data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(serializer.data, status=status.HTTP_200_OK)

    @decorators.action(
        methods=["get", "post"],
        detail=True,
        url_path="files",
    )
    def get_and_create_files(self, request, pk=None, *args, **kwargs):
        if request.method == "POST":
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        filterset = ProjectAsset.objects.filter(project=pk)
        qs = filterset
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        summary="Project Calendar View",
        description=(
            "Calendar view API for projects with estimated delivery dates. "
            "Returns paginated list of projects with minimal information suitable for calendar display, "
            "including summary statistics. "
            "\n\n**Role-based filtering:**\n"
            "- Clients see only their own projects\n"
            "- Managers/staff see all projects\n\n"
            "**Response includes:**\n"
            "- Paginated project list (with embedded timeline if requested)\n"
            "- Summary statistics: active projects, total projects, completed projects in query period\n"
            "- Optional timeline embedded in each project object showing status periods with durations"
        ),
        parameters=[
            OpenApiParameter(
                name="month",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Filter by month (1-12). Must be used together with 'year' parameter.",
                required=False,
            ),
            OpenApiParameter(
                name="year",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Filter by year (e.g., 2024). Must be used together with 'month' parameter.",
                required=False,
            ),
            OpenApiParameter(
                name="start_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                description="Filter projects with estimated end date >= this date (YYYY-MM-DD format)",
                required=False,
            ),
            OpenApiParameter(
                name="end_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                description="Filter projects with estimated end date <= this date (YYYY-MM-DD format)",
                required=False,
            ),
            OpenApiParameter(
                name="status",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Filter by project status",
                required=False,
                enum=[
                    "pending",
                    "owner_approved",
                    "in_progress",
                    "on_hold",
                    "review",
                    "revision",
                    "approved",
                    "completed",
                    "cancelled",
                    "archived",
                ],
            ),
            OpenApiParameter(
                name="search",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Search by project name or code (case-insensitive partial match)",
                required=False,
            ),
            OpenApiParameter(
                name="project_id",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Filter by specific project ID",
                required=False,
            ),
            OpenApiParameter(
                name="timeline",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                description=(
                    "Include timeline data showing status periods with durations. "
                    "If true, returns timeline for projects in the current page (paginated results only). "
                    "Timeline shows when each status started, ended, and how long it lasted."
                ),
                required=False,
            ),
        ],
        responses={
            200: ProjectCalendarSerializer(many=True),
        },
        tags=["project"],
    )
    @decorators.action(detail=False, url_path="calendar")
    def calendar(self, request):
        """
        Calendar view API for projects with estimated delivery dates.

        Query Parameters:
        - month: Filter by month (1-12)
        - year: Filter by year (e.g., 2024)
        - start_date: Filter by start date (YYYY-MM-DD)
        - end_date: Filter by end date (YYYY-MM-DD)
        - status: Filter by project status
        - search: Search by project name or code
        - project_id: Filter by specific project ID
        - timeline: Include timeline data (true/false)

        Returns:
        Projects with minimal info including:
        - id, code, name, status, status_display
        - est_end_date, completed_at, start_date
        - client info
        - is_overdue flag

        Response includes summary statistics (project-only):
        - active_projects: Count of active projects in filtered queryset
        - total_projects: Total count of projects in filtered queryset
        - completed_this_month: Count of projects completed in the query period (month/year)

        Optional timeline data (when timeline=true):
        - Timeline is embedded in each project object in results
        - Each project has a 'timeline' array with status periods
        - Only includes timeline for projects in the current page (paginated results)
        - Each status period in timeline shows:
          - status: Status code (e.g., "pending", "in_progress")
          - status_display: Human-readable status name
          - started_at: When the status began (timestamp)
          - ended_at: When the status changed (timestamp, or null if current status)
          - duration_seconds: Duration in seconds (null if ongoing)
          - duration_display: Human-readable duration (e.g., "2d 5h 30m" or "3h 15m (ongoing)")
          - comment: Any comment associated with the status change
        - Timeline sorted chronologically (earliest to latest) within each project

        Role-based filtering:
        - Clients see only their own projects
        - Managers/staff see all projects
        """
        from project.constants import ProjectStatusChoices

        qs = self.get_queryset()

        # Apply role-based filtering (clients see only their projects)
        if request.user.role == UserRoleChoices.CLIENT:
            qs = qs.filter(client=request.user)

        # Filter by project_id if provided
        project_id = request.query_params.get("project_id")
        if project_id:
            qs = qs.filter(id=project_id)

        # Filter by month and year
        month = request.query_params.get("month")
        year = request.query_params.get("year")

        # Track if we have month/year for statistics
        has_month_year_filter = bool(month and year)

        if month and year:
            try:
                month = int(month)
                year = int(year)
                # Filter projects with est_end_date in the specified month
                qs = qs.filter(
                    est_end_date__month=month,
                    est_end_date__year=year,
                )
            except (ValueError, TypeError):
                pass

        # Filter by date range
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")

        if start_date:
            qs = qs.filter(est_end_date__gte=start_date)
        if end_date:
            qs = qs.filter(est_end_date__lte=end_date)

        # Filter by status
        status_param = request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param)

        # Search by name or code
        search = request.query_params.get("search")
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(code__icontains=search))

        # Order by estimated end date (ascending - earlier dates first)
        qs = qs.order_by("est_end_date")

        # Calculate summary statistics based on filtered queryset
        # Active statuses exclude terminal states
        active_statuses = ~Q(
            status__in=[
                ProjectStatusChoices.COMPLETED,
                ProjectStatusChoices.CANCELLED,
                ProjectStatusChoices.ARCHIVED,
            ]
        )

        # Count active projects in filtered queryset
        active_projects_count = qs.filter(active_statuses).count()

        # Total projects in filtered queryset
        total_projects_count = qs.count()

        # Count completed projects based on query month/year
        if has_month_year_filter and month and year:
            completed_projects_count = qs.filter(
                completed_at__month=month, completed_at__year=year
            ).count()
        else:
            # If no month/year filter, count all completed projects in queryset
            completed_projects_count = qs.filter(
                status=ProjectStatusChoices.COMPLETED
            ).count()

        # Build statistics dictionary
        statistics = {
            "active_projects": active_projects_count,
            "total_projects": total_projects_count,
            "completed_this_month": completed_projects_count,
        }

        # Paginate and serialize
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        results_data = serializer.data

        # Include timeline data if requested - embed in each project
        timeline_param = request.query_params.get("timeline", "").lower()
        include_timeline = timeline_param in ["true", "1", "yes"]

        if include_timeline and page:
            from django.utils import timezone

            # Get project IDs from the paginated results only
            project_ids = [project.id for project in page]

            # Fetch status tracking for these projects
            timeline_qs = (
                ProjectStatusTracking.objects.filter(project_id__in=project_ids)
                .select_related("project")
                .order_by("project_id", "created_at")
            )

            # Build timeline data for each project
            timeline_by_project = {}
            for project_id in project_ids:
                project_tracking = timeline_qs.filter(project_id=project_id).order_by(
                    "created_at"
                )

                status_periods = []
                tracking_list = list(project_tracking)

                for i, tracking in enumerate(tracking_list):
                    # Determine when this status started
                    started_at = tracking.created_at

                    # Determine when this status ended
                    # If there's a next status change, use its created_at
                    # Otherwise, it's the current status (ended_at = None)
                    if i + 1 < len(tracking_list):
                        ended_at = tracking_list[i + 1].created_at
                        # Calculate duration
                        duration_delta = ended_at - started_at
                        duration_seconds = int(duration_delta.total_seconds())

                        # Format duration in a human-readable way
                        days = duration_delta.days
                        hours = duration_delta.seconds // 3600
                        minutes = (duration_delta.seconds % 3600) // 60

                        duration_parts = []
                        if days > 0:
                            duration_parts.append(f"{days}d")
                        if hours > 0:
                            duration_parts.append(f"{hours}h")
                        if minutes > 0:
                            duration_parts.append(f"{minutes}m")

                        duration_display = (
                            " ".join(duration_parts) if duration_parts else "< 1m"
                        )
                    else:
                        # Current status - no end time yet
                        ended_at = None
                        duration_seconds = None

                        # Calculate duration from start to now
                        duration_delta = timezone.now() - started_at
                        days = duration_delta.days
                        hours = duration_delta.seconds // 3600
                        minutes = (duration_delta.seconds % 3600) // 60

                        duration_parts = []
                        if days > 0:
                            duration_parts.append(f"{days}d")
                        if hours > 0:
                            duration_parts.append(f"{hours}h")
                        if minutes > 0:
                            duration_parts.append(f"{minutes}m")

                        duration_display = (
                            " ".join(duration_parts) + " (ongoing)"
                            if duration_parts
                            else "< 1m (ongoing)"
                        )

                    status_periods.append(
                        {
                            "status": tracking.new_status,
                            "status_display": tracking.get_new_status_display(),
                            "started_at": started_at,
                            "ended_at": ended_at,
                            "duration_seconds": duration_seconds,
                            "duration_display": duration_display,
                            "comment": tracking.comment,
                        }
                    )

                timeline_by_project[project_id] = status_periods

            # Add timeline to each project in results
            for project_data in results_data:
                project_id = project_data["id"]
                project_data["timeline"] = timeline_by_project.get(project_id, [])

        paginated_response = self.get_paginated_response(results_data)

        # Add statistics to response
        paginated_response.data["statistics"] = statistics

        return paginated_response

    @decorators.action(methods=["get"], detail=True, url_path="merch-items")
    def merch_items(self, request, pk, *args, **kwargs):
        merch_items = ProjectMerchItem.objects.filter(project=pk).select_related(
            "merch_item", "decoration_method"
        )
        page = self.paginate_queryset(merch_items)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["get"], detail=False, url_path="list-mini")
    def list_mini(self, request, *args, **kwargs):
        """
        Mini list of projects with only essential fields.
        """
        qs = self.filter_queryset(Project.objects.all().select_related("client"))
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)


class ProjectProposalViewSet(BaseModelViewSet):
    queryset = ProjectProposal.objects.select_related("project")
    serializer_class = ProjectProposalSerializer
    filterset_class = ProjectProposalFilterSet

    audience_lookups = {
        UserRoleChoices.CLIENT: "project__client",
    }


class MerchandiseOrderViewSet(ProjectViewSet):
    queryset = MerchandiseOrder.objects.all()
    serializer_class = MerchandiseOrderSerializer
