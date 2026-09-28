import os
import tempfile
import traceback
from pathlib import Path

from django.db import transaction
from django.db.models import (
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    FloatField,
    Q,
    Sum,
    Value,
)
from django.db.models.functions import (
    Cast,
    Coalesce,
    Extract,
    ExtractSecond,
    JSONObject,
    Round,
)
from django.http import JsonResponse
from django.utils import timezone
from django.utils.timezone import timedelta
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import decorators, parsers, response, status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from ai_agents.agents import generate_tasks_for_project
from ai_agents.services.general_invoice_extractor import GeneralInvoiceExtractionService
from app.utils.filters import (
    AudienceFilter,
    ExtendedSearchFilter,
    ProximityOrderingFilter,
    client_company_audience_lookups,
)
from app.utils.views import BaseModelViewSet, ExportMixin
from client.constants import OrderStatusChoices
from library.serializers import AssetSerializer
from project.constants import (
    ProductionStageChoices,
    ProjectStatusChoices,
    TaskStatusChoices,
)
from project.filters import (
    AdditionalFeeFilterSet,
    ProjectFilterSet,
    ProjectProposalFilterSet,
)
from project.models import (
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectMerchItem,
    ProjectProposal,
    ProjectStatusTracking,
    Task,
)
from project.models.project import ArchivedProject, ProjectAdditionalFee
from project.serializers import (
    MerchandiseOrderSerializer,
    ProjectAdditionalFeeSerializer,
    ProjectAssetSerializer,
    ProjectCalendarSerializer,
    ProjectMiniSerializer,
    ProjectOrderRowSerializer,
    ProjectProposalSerializer,
    ProjectSerializer,
    ProjectStatusTrackingSerializer,
    ProjectStatusUpdateSerializer,
    TaskPlanFeedbackBulkCreateSerializer,
    TaskPlanFeedbackSerializer,
    TaskSerializer,
)
from project.serializers.project import (
    ProjectClientAttentionQuoteSerializer,
    ProjectClientAttentionTaskSerializer,
    ProjectMerchItemSerializer,
    ProjectNeedAttentionOfClientSerializer,
    UploadAsanaProjectSerializer,
)
from project.services.calendar_service import ProjectCalendarService
from project.views.task import role_audience_lookups as tasks_role_audience_lookups
from quoting.models import Quote, QuoteStatusChoices
from user.constants import UserRoleChoices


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


INCOMPLETE_MILESTONE_STATUSES = [
    TaskStatusChoices.AWAITING_APPROVAL,
    TaskStatusChoices.PENDING,
    TaskStatusChoices.IN_PROGRESS,
    TaskStatusChoices.BLOCKED,
    TaskStatusChoices.PAUSED,
    TaskStatusChoices.SUBMITTED,
    TaskStatusChoices.REVIEW,
]

CLIENT_FACING_STAGES = [
    {"key": "discovery", "label": "Discovery"},
    {"key": "in_design", "label": "In Design"},
    {"key": "in_production", "label": "In Production"},
    {"key": "shipped", "label": "Shipped"},
    {"key": "completed", "label": "Completed"},
]


def get_client_facing_stage(project):
    latest_order = project.customer_orders.order_by("-created_at").first()

    if project.status == ProjectStatusChoices.COMPLETED:
        return "completed"

    if latest_order and latest_order.status == OrderStatusChoices.DELIVERED:
        return "completed"

    if latest_order and latest_order.status == OrderStatusChoices.IN_DELIVERY:
        return "shipped"

    prod_task = (
        project.tasks.exclude(production_stage__isnull=True)
        .exclude(production_stage="")
        .order_by("-updated_at")
        .first()
    )

    if prod_task:
        if prod_task.production_stage == ProductionStageChoices.IN_PRODUCTION:
            return "in_production"
        if prod_task.production_stage == ProductionStageChoices.IN_DESIGN:
            return "in_design"

    if project.status == ProjectStatusChoices.IN_PROGRESS:
        return "in_design"

    return "discovery"


# Create your views here.
class ProjectViewSet(BaseModelViewSet, ExportMixin):
    queryset = (
        Project.objects.select_related(
            "client",
            "delivery_method",
            "work_type",
        )
        .prefetch_related("proposal", "merch_items")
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
        "need_attention_of_client": ProjectNeedAttentionOfClientSerializer,
        "upload_asana_project": UploadAsanaProjectSerializer,
        "plan_feedback": TaskPlanFeedbackBulkCreateSerializer,
    }
    filter_backends = [
        ProximityOrderingFilter,
        AudienceFilter,
        DjangoFilterBackend,
        ExtendedSearchFilter,
        AudienceFilter,
    ]

    audience_lookups = client_company_audience_lookups("client")
    ordering = ["order", "id"]
    search_fields = ["name", "client__name", "client__email", "client__username"]
    ordering_fields = [
        "id",
        "name",
        "status",
        "created_at",
        "client",
        "order",
    ]

    def get_queryset(self):
        qs = super().get_queryset()
        request = self.request
        user = self.request.user

        count_action_required_annotations_for_role = {
            UserRoleChoices.CLIENT: Count(
                "tasks",
                filter=Q(
                    tasks__status=TaskStatusChoices.REVIEW, tasks__parent__isnull=True
                ),
                distinct=True,
            )  # TODO: for each role, add a filter to count the number of tasks with status 'review' for that role
        }  # add a flag to indicate that the user has action required tasks

        main_tasks_filter = tasks_filtered_for_user(request.user) & (
            Q(tasks__parent__isnull=True) | Q(tasks__parent_version__isnull=True)
        )

        qs = qs.annotate(
            task_summary=JSONObject(
                count_total=Count("tasks", filter=main_tasks_filter),
                count_todo=Count(
                    "tasks",
                    filter=Q(
                        tasks__status__in=[
                            TaskStatusChoices.PENDING,
                            TaskStatusChoices.AWAITING_APPROVAL,
                        ],
                    )
                    & main_tasks_filter,
                ),
                count_ongoing=Count(
                    "tasks",
                    filter=Q(
                        tasks__status__in=[
                            TaskStatusChoices.IN_PROGRESS,
                            TaskStatusChoices.REVIEW,
                        ],
                    )
                    & main_tasks_filter,
                ),
                count_completed=Count(
                    "tasks",
                    filter=Q(tasks__status__in=[TaskStatusChoices.COMPLETED])
                    & main_tasks_filter,
                ),
            )
        )

        return qs.annotate(
            count_action_required=count_action_required_annotations_for_role.get(
                request.user.role, Value(0)
            )
        )

    @decorators.action(detail=False, methods=["get"], url_path="pipeline-summary")
    def pipeline_summary(self, request, *args, **kwargs):
        filtered_project_ids = self.filter_queryset(self.get_queryset()).values("id")
        queryset = Project.objects.filter(id__in=filtered_project_ids)

        summary = queryset.aggregate(
            active_projects=Count(
                "id",
                filter=Q(status=ProjectStatusChoices.IN_PROGRESS),
                distinct=True,
            ),
            revenue=Coalesce(
                Sum(
                    "invoices__total_amount",
                    filter=Q(
                        invoices__bill_date__month=timezone.now().month,
                        invoices__bill_date__year=timezone.now().year,
                    ),
                ),
                Value(0),
                output_field=DecimalField(max_digits=16, decimal_places=3),
            ),
            pending_approval=Count(
                "id",
                filter=Q(status=ProjectStatusChoices.PENDING),
                distinct=True,
            ),
        )

        return Response(summary)

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="need-attention-of-client",
        url_name="need-attention-of-client",
    )
    def need_attention_of_client(self, request, pk=None):
        project = self.get_object()
        today = timezone.localdate()

        review_tasks = (
            Task.objects.filter(
                project=project,
                parent__isnull=True,
                status=TaskStatusChoices.REVIEW,
            )
            .select_related("project")
            .order_by("created_at")
        )

        sent_quotes = (
            Quote.objects.filter(project=project, status=QuoteStatusChoices.SENT)
            .select_related("project")
            .order_by("created_at")
        )

        serializer_context = {**self.get_serializer_context(), "today": today}
        items = list(
            ProjectClientAttentionTaskSerializer(
                review_tasks, many=True, context=serializer_context
            ).data
        ) + list(
            ProjectClientAttentionQuoteSerializer(
                sent_quotes, many=True, context=serializer_context
            ).data
        )

        items.sort(
            key=lambda item: (
                not item["has_passed_due_date"],
                item["created_date"] or timezone.now(),
            )
        )

        serializer = self.get_serializer(
            {
                "project_id": project.id,
                "project_name": project.name,
                "count": len(items),
                "items": items,
            }
        )
        return Response(serializer.data)

    @decorators.action(detail=False, methods=["get"], url_path="export/xlsx")
    def export_xlsx(self, request):
        return super().export_xlsx(
            request,
            queryset=self.filter_queryset(self.get_queryset()),
            columns=[
                "id",
                "name",
                "status",
                "work_type__name",
                "desired_due_date",
                "priority",
                "client__name",
                "created_at",
            ],
            rename_columns={
                "id": "ID",
                "name": "Project Name",
                "status": "Status",
                "client__name": "Client",
                "created_at": "Created At",
                "priority": "Priority",
                "work_type__name": "Work Type",
                "desired_due_date": "Due Date",
            },
            ordered_column=["id"],
            filename=f"Purchase Orders {timezone.now()}",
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

        try:
            # Run the AI agent to generate tasks
            result = generate_tasks_for_project(project.id)
        except Exception as e:
            traceback.print_exc()
            return JsonResponse(
                {
                    "success": False,
                    "error": str(e),
                    "message": f"Failed to generate tasks for project {project.id}",
                }
            )

        if not result.get("success"):
            return response.Response(
                {
                    "success": False,
                    "error": result.get("error", "Failed to generate tasks"),
                    "details": result.get("traceback", ""),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        tasks = Task.objects.filter(project=project).select_related(
            "project", "assignee"
        )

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

    @extend_schema(
        summary="Bulk create task plan feedback",
        description=(
            "Store PM review decisions for an AI-generated task plan. "
            "Accepts a list of feedback rows sharing one review_session_id."
        ),
        request=TaskPlanFeedbackBulkCreateSerializer,
        responses={201: TaskPlanFeedbackSerializer(many=True)},
    )
    @decorators.action(methods=["post"], detail=True, url_path="plan-feedback")
    @transaction.atomic
    def plan_feedback(self, request, pk=None, *args, **kwargs):
        project = self.get_object()
        serializer = self.get_serializer(
            data=request.data,
            context={**self.get_serializer_context(), "project": project},
        )
        serializer.is_valid(raise_exception=True)
        created = serializer.save()
        return response.Response(
            TaskPlanFeedbackSerializer(created, many=True).data,
            status=status.HTTP_201_CREATED,
        )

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
            "Calendar view API for projects grouped by date for calendar display. "
            "Returns calendar events grouped by date with summary statistics. "
            "\n\n**Date Filtering Logic:**\n"
            "Projects are shown on the calendar based on multiple date fields:\n"
            "- For completed projects: shown on completed_at date\n"
            "- For active projects: shown on est_end_date or desired_due_date\n"
            "- Filters check est_end_date, owner_approved_at, and completed_at fields\n\n"
            "**Role-based filtering:**\n"
            "- Clients see only their own projects\n"
            "- Managers/staff see all projects\n\n"
            "**Response includes:**\n"
            '- calendar_events: Projects grouped by date {"YYYY-MM-DD": [projects]}\n'
            "- metrics: Summary statistics (active, total, completed counts)\n"
            "- Optional timeline embedded in each project when timeline=true"
        ),
        parameters=[
            OpenApiParameter(
                name="month",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Filter by month (1-12). Must be used together with 'year' parameter. Checks est_end_date, owner_approved_at, and completed_at.",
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
                description="Filter projects with date fields >= this date (YYYY-MM-DD format). Checks est_end_date, owner_approved_at, and completed_at.",
                required=False,
            ),
            OpenApiParameter(
                name="end_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                description="Filter projects with date fields <= this date (YYYY-MM-DD format). Checks est_end_date, owner_approved_at, and completed_at.",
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
                    "Timeline is embedded in each project object. "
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
        Calendar view API for projects grouped by date.

        Query Parameters:
        - month: Filter by month (1-12)
        - year: Filter by year (e.g., 2024)
        - start_date: Filter by start date (YYYY-MM-DD)
        - end_date: Filter by end date (YYYY-MM-DD)
        - status: Filter by project status
        - search: Search by project name or code
        - project_id: Filter by specific project ID
        - timeline: Include timeline data (true/false)
        """
        # Initialize calendar service
        calendar_service = ProjectCalendarService(
            queryset=self.filter_queryset(self.get_queryset()),
            user=request.user,
            query_params=request.query_params,
        )

        # Apply filters to queryset
        filtered_qs = calendar_service.apply_filters()

        # Calculate metrics
        metrics = calendar_service.calculate_metrics(filtered_qs)

        # Fetch all projects (no pagination for calendar view)
        projects = filtered_qs.all()

        # Serialize projects
        serializer = self.get_serializer(projects, many=True)
        projects_data = serializer.data

        # Include timeline data if requested
        if calendar_service.should_include_timeline() and projects:
            timeline_by_project = calendar_service.build_timeline_data(projects)

            # Embed timeline data in each project
            for project_data in projects_data:
                project_id = project_data["id"]
                project_data["timeline"] = timeline_by_project.get(project_id, [])

        # Build final response
        response_data = {
            "month": calendar_service.get_month_string(),
            "metrics": metrics,
            "projects": list(projects_data),
        }

        return response.Response(response_data)

    @decorators.action(methods=["get"], detail=False, url_path="list-mini")
    def list_mini(self, request, *args, **kwargs):
        """
        Mini list of projects with only essential fields.
        """
        qs = self.filter_queryset(Project.objects.all().select_related("client"))
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="client", type=OpenApiTypes.INT, location=OpenApiParameter.QUERY
            ),
            OpenApiParameter(
                name="search", type=OpenApiTypes.STR, location=OpenApiParameter.QUERY
            ),
        ],
    )
    @decorators.action(methods=["get"], detail=False, url_path="time-tracking")
    def list_total_billable_timer(self, request, *args, **kwargs):
        qs = self.filter_queryset(
            Project.objects.alias(
                total_tasks_elapsed_time=(
                    Sum(
                        "tasks__timer_elapsed",
                        filter=Q(tasks__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_subtask_elapsed_time=(
                    Sum(
                        "tasks__subtasks__timer_elapsed",
                        filter=Q(tasks__subtasks__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_revision_elapsed_time=(
                    Sum(
                        "tasks__revisions__timer_elapsed",
                        filter=Q(tasks__revisions__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
            )
            .annotate(
                total_duration=F("total_tasks_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time"),
                total_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
            )
            .values("id", "name", "total_elapsed_hour", "hourly_rate")
            .order_by("-total_elapsed_hour")
        )
        return self.get_paginated_response(self.paginate_queryset(qs))

    @decorators.action(methods=["get"], detail=True, url_path="time-tracking")
    def retrieve_total_billable_timer(self, request, pk, *args, **kwargs):
        qs = (
            Project.objects.alias(
                total_tasks_elapsed_time=(
                    Sum(
                        "tasks__timer_elapsed",
                        filter=Q(tasks__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_subtask_elapsed_time=(
                    Sum(
                        "tasks__subtasks__timer_elapsed",
                        filter=Q(tasks__subtasks__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
                total_revision_elapsed_time=(
                    Sum(
                        "tasks__revisions__timer_elapsed",
                        filter=Q(tasks__revisions__is_timer_running=False)
                        & Q(tasks__is_timer_billable=True),
                        default=timedelta(0),
                    )
                ),
            )
            .annotate(
                total_duration=F("total_tasks_elapsed_time")
                + F("total_subtask_elapsed_time")
                + F("total_revision_elapsed_time"),
                total_elapsed_hour=Round(
                    ExpressionWrapper(
                        Extract("total_duration", "epoch") / Value(3600.0),
                        output_field=FloatField(),
                    ),
                    2,
                ),
            )
            .values("id", "name", "total_elapsed_hour", "hourly_rate")
            .order_by("-total_elapsed_hour")
            .filter(id=pk)
            .first()
        )
        print(qs)
        return response.Response(qs)

    # TODO: REMOVE THE upload-asana-project METHOD IF NOT NEEDED ANYMORE. UNSAFE
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="upload-asana-project",
        permission_classes=[],
        parser_classes=[MultiPartParser],
    )
    def upload_asana_project(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(
            status=status.HTTP_201_CREATED, data={"message": "Success"}
        )

    @decorators.action(detail=False, methods=["patch"], url_path="reorder")
    @transaction.atomic
    def reorder(self, request):
        serializer = ProjectOrderRowSerializer(data=request.data, many=True)

        serializer.is_valid(raise_exception=True)

        payload = serializer.validated_data

        project_map = {
            project.id: project
            for project in Project.objects.filter(id__in=[x["id"] for x in payload])
        }

        updated_projects = []

        for item in payload:
            project = project_map[item["id"]]
            project.order = item["order"]

            updated_projects.append(project)

        Project.objects.bulk_update(updated_projects, ["order"])

        updated_queryset = Project.objects.filter(
            id__in=[project.id for project in updated_projects]
        ).order_by("order")

        response_serializer = ProjectSerializer(updated_queryset, many=True)

        return Response(response_serializer.data, status=status.HTTP_200_OK)

    @decorators.action(
        detail=True, methods=["get"], url_path="next-milestone-banner-task"
    )
    def nextMilestoneBannerTask(self, request, pk=None):
        project = self.get_object()
        next_milestone = (
            Task.objects.filter(
                project=project,
                status__in=INCOMPLETE_MILESTONE_STATUSES,
                due_at__isnull=False,
            )
            .order_by("due_at")
            .first()
        )

        if next_milestone is None:
            return Response({"next_milestone": None})

        return Response(
            {
                "next_milestone": {
                    "task_id": next_milestone.id,
                    "name": next_milestone.name,
                    "estimated_date": next_milestone.due_at.date().isoformat(),
                    "status": next_milestone.status,
                }
            }
        )

    @decorators.action(
        detail=True,
        methods=["get"],
        url_path="client-facing-stage",
        url_name="client-facing-stage",
    )
    def client_facing_stage(self, request, pk=None):
        project = self.get_object()
        current_stage = get_client_facing_stage(project)
        current_index = next(
            index
            for index, stage in enumerate(CLIENT_FACING_STAGES)
            if stage["key"] == current_stage
        )

        stages = [
            {
                **stage,
                "is_current": index == current_index,
                "is_completed": index < current_index,
            }
            for index, stage in enumerate(CLIENT_FACING_STAGES)
        ]

        return Response(
            {
                "client_facing_stage": current_stage,
                "stages": stages,
            }
        )


class ProjectProposalViewSet(BaseModelViewSet):
    queryset = ProjectProposal.objects.select_related("project")
    serializer_class = ProjectProposalSerializer
    filterset_class = ProjectProposalFilterSet

    audience_lookups = {
        UserRoleChoices.CLIENT: "project__client",
    }


class ArchivedProjectViewSet(ProjectViewSet):
    queryset = (
        ArchivedProject.objects.select_related(
            "client",
        )
        .prefetch_related("proposal", "tasks")
        .all()
    )
    http_method_names = ["get", "patch"]

    @decorators.action(methods=["patch"], detail=True, url_path="unarchive")
    def unarchive(self, request, pk=None, *args, **kwargs):
        project = self.get_object()
        project.status = "pending"
        project.archived_at = None
        project.save(update_fields=["status", "archived_at"])
        return response.Response({"id": project.id, "status": project.status})


class MerchandiseOrderViewSet(ProjectViewSet):
    queryset = MerchandiseOrder.objects.all()
    serializer_class = MerchandiseOrderSerializer


class ProjectAdditionalFeeViewSet(BaseModelViewSet):
    queryset = ProjectAdditionalFee.objects.all()
    serializer_class = ProjectAdditionalFeeSerializer
    filterset_class = AdditionalFeeFilterSet

    @extend_schema(
        operation_id="aggregate_invoices_for_billing",
        summary="Aggregate Multiple Vendor Invoices for Client Billing",
        description="""
            Upload multiple vendor invoices (PDF or images) to extract and aggregate data for billing.

            **Supported File Types:**
            - PDF files (.pdf)
            - Images: PNG, JPG, JPEG, WebP, GIF, BMP

            **Process:**
            1. Extract structured data from each file using AI (GPT-4o-mini vision)
            2. Find the matching Purchase Order for each invoice
            3. Match line items to PO items using SKU, product name, color/size
            4. Back-track to Sell Orders and Clients
            5. Group all products by Client

            **Response Structure:**
            - Grouped by client, then by sell order, then by product
            - Each product shows ALL invoices it appeared in with pricing
            - Totals calculated per product and per client

            **Use Case:**
            Preview aggregated invoice data before creating client bills.
            This endpoint does NOT create Bill records - it only returns JSON for visualization.
            """,
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {"type": "string", "format": "binary"},
                        "description": "Multiple vendor invoice files (PDF or images: PNG, JPG, JPEG, WebP, GIF, BMP)",
                    }
                },
                "required": ["files"],
            }
        },
        responses={
            200: OpenApiResponse(
                description="Successfully processed and aggregated invoices"
            ),
            400: OpenApiResponse(
                description="Bad request - no files or invalid file type"
            ),
            500: OpenApiResponse(description="Server error during processing"),
        },
        tags=["Bills - Invoice Aggregation"],
    )
    @decorators.action(
        methods=["post"],
        detail=False,
        url_path="extract-general-invoice",
        url_name="extract_general_invoice",
        parser_classes=[parsers.MultiPartParser, parsers.FormParser],
    )
    def extract_general_invoice(self, request, *args, **kwargs):
        """
        Extract billing data from any invoice (PDF or image).

        This is a general-purpose invoice extractor that works with ANY invoice type,
        not just vendor invoices tied to Purchase Orders.

        Supports: PDF, PNG, JPG, JPEG, WebP, GIF, BMP

        Returns extracted line items that can be added to bills as additional services.
        """
        file = request.FILES.get("file")

        if not file:
            return response.Response(
                {
                    "success": False,
                    "error": "No file provided. Upload a PDF or image file.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        file_ext = os.path.splitext(file.name.lower())[1]
        if file_ext not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
            return response.Response(
                {
                    "success": False,
                    "error": f"Invalid file type: {file.name}. Supported types: PDF, PNG, JPG, JPEG, WebP, GIF, BMP",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            service = GeneralInvoiceExtractionService()
            result = service.extract_from_file_object(file, file.name)

            # Convert Pydantic model to dict for JSON response
            return response.Response(
                {
                    "success": True,
                    "data": result.model_dump(mode="json"),
                },
                status=status.HTTP_200_OK,
            )

        except Exception as e:
            return response.Response(
                {"success": False, "error": f"Extraction failed: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
