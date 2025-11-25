import tempfile
from pathlib import Path

from django.db.models import Q, Count, FilteredRelation, Value
from django.db.models.functions import JSONObject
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
    ProjectProposal,
    Task,
)

from project.serializers import (
    MerchandiseOrderSerializer,
    ProjectAssetSerializer,
    ProjectProposalSerializer,
    ProjectSerializer,
    ProjectStatusUpdateSerializer,
    TaskSerializer,
)
from user.constants import UserRoleChoices
from project.views.task import role_audience_lookups


def tasks_filtered_for_user(user):
    # role_audience_lookups.get(user.role)
    return Q()  # Default: no filtering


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


class MerchandiseOrderViewSet(ProjectViewSet):
    queryset = MerchandiseOrder.objects.all()
    serializer_class = MerchandiseOrderSerializer
