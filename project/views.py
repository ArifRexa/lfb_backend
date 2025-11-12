from django.db.models import Q, Count, Value
from rest_framework import decorators, response, status
from drf_spectacular.utils import OpenApiParameter, extend_schema, OpenApiResponse

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from ai_agents.agents import generate_tasks_for_project
from project.constants import TaskStatusChoices
from project.filters import (
    ProjectFilterSet,
    ProjectProposalFilterSet,
    TaskAssetFilterSet,
    TaskFilterSet,
    TaskFilterSet,
)
from project.models import (
    MerchandiseOrder,
    Project,
    ProjectAsset,
    ProjectProposal,
    SubTask,
    Task,
    TaskAsset,
    TaskAssetEntryTypeChoices,
    TaskComment,
    TaskRevision,
    WorkType,
)
from project.models.utils import DeliveryMethod
from project.serializers import (
    AcceptAISuggestionSerializer,
    MerchandiseOrderSerializer,
    ProjectAssetSerializer,
    ProjectProposalSerializer,
    ProjectSerializer,
    ProjectStatusUpdateSerializer,
    TaskAssetSerializer,
    TaskAssignmentSerializer,
    TaskCommentSerializer,
    TaskRevisionDescriptionSerializer,
    TaskRevisionSerializer,
    TaskSerializer,
    TaskUpdateStatusSerializer,
)
from project.serializers.utils import (
    DeliveryMethodSerializer,
    WorkTypeCatalogSerializer,
    WorkTypeSerializer,
)
from user.constants import UserRoleChoices


# Create your views here.
class ProjectViewSet(BaseModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
    filterset_class = ProjectFilterSet
    action_serializers = {
        "generate_tasks": None,
        "update_status": ProjectStatusUpdateSerializer,
        "get_and_create_files": ProjectAssetSerializer,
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
        return (
            super()
            .get_queryset()
            .annotate(
                count_action_required=count_action_required_annotations_for_role.get(
                    request.user.role, Value(0)
                )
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

        # Get the created tasks from the database
        task_ids = result.get("metrics", {}).get("tasks_created_ids", [])
        tasks = Task.objects.filter(id__in=task_ids).select_related(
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


class ProjectProposalViewSet(BaseModelViewSet):
    queryset = ProjectProposal.objects.select_related("project")
    serializer_class = ProjectProposalSerializer
    filterset_class = ProjectProposalFilterSet

    audience_lookups = {
        UserRoleChoices.CLIENT: "project__client",
    }


class TaskViewSet(BaseModelViewSet):
    queryset = Task.objects.all().annotate(
        subtask_count=Count("subtasks"), count_revisions=Count("revisions")
    )
    serializer_class = TaskSerializer
    filterset_class = TaskFilterSet
    action_serializers = {
        "assign_user": TaskAssignmentSerializer,
        "get_and_create_files": TaskAssetSerializer,
        "update_status": TaskUpdateStatusSerializer,
        "create_or_add_comments": TaskCommentSerializer,
        "create_or_add_revision": TaskRevisionSerializer,
    }
    # action_querysets = {
    #     "list": Task.objects.filter(parent__isnull=True).annotate(
    #         subtask_count=Count("subtasks")
    #     )
    # }

    audience_lookups = {
        UserRoleChoices.PROJECT_MANAGER: lambda user: Q(assignee=user)
        | Q(assigned_by=user)
        | Q(assignee__isnull=True)
        | Q(assigned_by__isnull=True),
        UserRoleChoices.DESIGN_LEAD: lambda user: Q(assignee=user)
        | Q(assigned_by=user)
        | Q(
            assignee__superior=user
        ),  # either the task was assigned by the user or assigned to the user or assigned to a jr under the user
        UserRoleChoices.PRODUCTION_LEAD: lambda user: Q(assignee=user)
        | Q(assigned_by=user)
        | Q(
            assignee__superior=user
        ),  # either the task was assigned by the user or assigned to the user or assigned to a jr under the user
        UserRoleChoices.JR_DESIGNER: lambda user: Q(assignee=user),
        UserRoleChoices.JR_PRODUCTION: lambda user: Q(assignee=user),
    }

    def get_queryset(self):
        user = self.request.user
        role = user.role
        role_based_annotations = {
            UserRoleChoices.CLIENT: Count(
                "id",
                filter=Q(
                    parent__isnull=True,
                    status=TaskStatusChoices.REVIEW,
                    project__client=user,
                ),
            ),
            UserRoleChoices.DESIGN_LEAD: Count(
                "subtasks",
                filter=Q(assigned_by=user, status=TaskStatusChoices.SUBMITTED),
            ),
            UserRoleChoices.DESIGN_LEAD: Count(
                "subtasks",
                filter=Q(assigned_by=user, status=TaskStatusChoices.SUBMITTED),
            ),
        }

        return (
            super()
            .get_queryset()
            .annotate(count_action_required=role_based_annotations.get(role, Value(0)))
        )

    @decorators.action(methods=["get"], detail=False, url_path="summary")
    def get_task_summary(self, request, *args, **kwargs):
        user = request.user
        role = user.role
        data = {}
        if role in [UserRoleChoices.DESIGN_LEAD, UserRoleChoices.PRODUCTION_LEAD]:
            data = Task.objects.filter(
                parent__isnull=True, assignee=user, pending_at__isnull=False
            ).aggregate(
                count_total=Count("id"),
                count_pending=Count("id", filter=Q(status=TaskStatusChoices.PENDING)),
                count_completed=Count(
                    "id", filter=Q(status=TaskStatusChoices.COMPLETED)
                ),
                count_in_progress=Count(
                    "id", filter=Q(status=TaskStatusChoices.IN_PROGRESS)
                ),
            )
        return response.Response(data)

    @decorators.action(methods=["post"], detail=True, url_path="assign-user")
    def assign_user(self, request, pk=None, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, instance=self.get_object(), partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(serializer.data)

    @decorators.action(methods=["get"], detail=True, url_path="subtasks")
    def get_subtasks(self, request, pk=None, *args, **kwargs):
        qs = SubTask.objects.filter(parent_id=pk)
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "entry_type",
                description="Type of entry to filter by",
                required=False,
                enum=TaskAssetEntryTypeChoices,
            )
        ]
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
        filterset = TaskAssetFilterSet(
            data=request.query_params,
            queryset=TaskAsset.objects.filter(task=pk),
            request=request,
        )
        qs = filterset.qs
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["patch"], detail=True, url_path="update-status")
    def update_status(self, request, pk=None, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, instance=self.get_object(), partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return response.Response(serializer.data)

    @extend_schema(
        request=AcceptAISuggestionSerializer,
        responses={
            200: OpenApiResponse(
                response=TaskSerializer,
                description="AI suggestion accepted successfully",
            ),
            400: OpenApiResponse(description="No pending AI suggestions to accept"),
            500: OpenApiResponse(description="Failed to accept AI suggestion"),
        },
        summary="Accept AI-suggested task changes",
        description=(
            "Accept AI-suggested changes and apply them to the task. "
            "Project Manager can optionally edit the AI suggestions before accepting. "
            "All fields in the request body are optional. If provided, they will replace "
            "the AI suggestions before applying to the task."
        ),
    )
    @decorators.action(methods=["post"], detail=True, url_path="accept-ai-suggestion")
    def accept_ai_suggestion(self, request, pk=None, *args, **kwargs):
        """
        Accept AI-suggested changes and apply them to the task.
        PM can optionally edit the AI suggestions before accepting.

        Request body (all optional):
        {
            "name": "Edited task name",
            "description": "Edited description",
            "priority": 2
        }
        """
        task = self.get_object()

        if task.ai_suggestion_status != Task.AISuggestionStatus.PENDING:
            return response.Response(
                {"success": False, "error": "No pending AI suggestions to accept"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Allow PM to edit the suggestions before accepting
        edited_name = request.data.get("name")
        edited_description = request.data.get("description")
        edited_priority = request.data.get("priority")

        # Apply PM's edits to the suggestion fields if provided
        if edited_name is not None:
            task.ai_suggested_name = edited_name
        if edited_description is not None:
            task.ai_suggested_description = edited_description
        if edited_priority is not None:
            task.ai_suggested_priority = edited_priority

        # Now accept the (possibly edited) suggestions
        success = task.accept_ai_suggestion()

        if success:
            serializer = self.get_serializer(task)
            return response.Response(
                {
                    "success": True,
                    "message": f'Task "{task.name}" updated and approved',
                    "task": serializer.data,
                }
            )
        else:
            return response.Response(
                {"success": False, "error": "Failed to accept AI suggestion"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(methods=["post"], detail=True, url_path="reject-ai-suggestion")
    def reject_ai_suggestion(self, request, pk=None, *args, **kwargs):
        """
        Reject AI-suggested changes and keep the original task data.
        PM endpoint to reject AI suggestions.
        """
        task = self.get_object()

        if task.ai_suggestion_status != Task.AISuggestionStatus.PENDING:
            return response.Response(
                {"success": False, "error": "No pending AI suggestions to reject"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        success = task.reject_ai_suggestion()

        if success:
            serializer = self.get_serializer(task)
            return response.Response(
                {
                    "success": True,
                    "message": f'AI suggestions rejected for task "{task.name}"',
                    "task": serializer.data,
                }
            )
        else:
            return response.Response(
                {"success": False, "error": "Failed to reject AI suggestion"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(methods=["post", "get"], detail=True, url_path="comments")
    def create_or_add_comments(self, request, pk, *args, **kwargs):
        if request.method == "POST":
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        else:
            qs = TaskComment.objects.filter(task=pk).order_by("-created_at")
            page = self.paginate_queryset(qs)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

    @decorators.action(methods=["get", "post"], detail=True, url_path="revisions")
    def create_or_add_revision(self, request, pk, *args, **kwargs):
        if request.method == "POST":
            serializer = self.get_serializer(
                data=request.data, instance=self.get_object()
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return response.Response(serializer.data)
        qs = TaskRevision.objects.filter(parent_version_id=pk).order_by("-created_at")
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=TaskRevisionDescriptionSerializer,
                description="AI-generated comprehensive revision description for the next revision",
            ),
            400: OpenApiResponse(description="Invalid task ID"),
            500: OpenApiResponse(description="Failed to generate description"),
        },
        summary="Generate AI revision description for next task revision",
        description=(
            "Analyzes task and all revisions with comments to generate description for the NEXT revision. "
            "If task has no revisions: uses task description + task comments. "
            "If task has revisions: uses task + ALL revision descriptions + LATEST revision comments."
        ),
    )
    @decorators.action(
        methods=["get"],
        detail=True,
        url_path="generate-revision-description",
    )
    def generate_revision_description(self, request, pk=None, *args, **kwargs):
        """
        Generate AI-powered comprehensive revision description based on comments.

        This endpoint:
        1. Takes a task_id
        2. If task has NO revisions: Uses task description + task comments
        3. If task HAS revisions: Uses task + ALL revision descriptions + LATEST revision comments
        4. Returns comprehensive description for the NEXT revision

        URL: GET /api/v1/tasks/{task_id}/generate-revision-description/

        No request body needed - all data is retrieved from the database.
        """
        from ai_agents.agents import generate_revision_description

        try:
            task_id_int = int(pk)
        except (ValueError, TypeError):
            return response.Response(
                {
                    "success": False,
                    "error": "Invalid task_id. Must be an integer.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Generate description using AI agent
        result = generate_revision_description(task_id=task_id_int)

        if not result.get("success"):
            return response.Response(
                result,
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # Return successful result
        return response.Response(result, status=status.HTTP_200_OK)


class WorkTypeViewSet(BaseModelViewSet):
    queryset = WorkType.objects.order_by("name")
    serializer_class = WorkTypeSerializer
    http_method_names = ["get"]

    @decorators.action(detail=True, methods=["get"], url_path="catalog")
    def catalog(self, request, pk=None):
        work_type = (
            self.get_queryset()
            .prefetch_related(
                "merch_categories__items__sizes",
                "merch_categories__items__decorations__decoration_method",
            )
            .get(pk=pk)
        )

        payload = {
            "work_type": WorkTypeCatalogSerializer(work_type).data,
            "delivery_methods": DeliveryMethodSerializer(
                DeliveryMethod.objects.order_by("-is_default", "name"), many=True
            ).data,
        }
        return response.Response(payload)


class MerchandiseOrderViewSet(ProjectViewSet):
    queryset = MerchandiseOrder.objects.all()
    serializer_class = MerchandiseOrderSerializer
