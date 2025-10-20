from django.db.models import Q, Count
from django.shortcuts import render
from rest_framework import decorators, response

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from project.ai.generate_tasks import generate_tasks_for_project
from project.constants import TaskStatusChoices
from project.filters import ProjectFilterSet, TaskAssetFilterSet, TaskFilterSet
from project.models import Project, SubTask, Task, TaskAsset
from project.serializers import (
    ProjectSerializer,
    TaskAssetSerializer,
    TaskAssignmentSerializer,
    TaskSerializer,
    TaskUpdateStatusSerializer,
)
from user.constants import UserRoleChoices


# Create your views here.
class ProjectViewSet(BaseModelViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
    filterset_class = ProjectFilterSet
    action_serializers = {"generate_tasks": None}

    audience_lookups: dict[UserRoleChoices, AudienceFilterFn | str] = {
        UserRoleChoices.CLIENT: "client",
    }

    @decorators.action(detail=True, url_path="generate-tasks")
    def generate_tasks(self, request, pk=None):
        """
        generate AI generated tasks for a given project
        """
        project = self.get_object()
        tasks = generate_tasks_for_project(project)
        page = self.paginate_queryset(tasks)
        serializer = TaskSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @decorators.action(detail=True, url_path="assets")
    def get_assets(self, request, pk=None):
        assets = self.get_object().assets.all()
        page = self.paginate_queryset(assets)
        serializer = AssetSerializer(page, many=True)
        return self.get_paginated_response(serializer.data)


class TaskViewSet(BaseModelViewSet):
    queryset = Task.objects.all().annotate(subtask_count=Count("subtasks"))
    serializer_class = TaskSerializer
    action_serializers = {
        "assign_user": TaskAssignmentSerializer,
        "get_and_create_files": TaskAssetSerializer,
        "update_status": TaskUpdateStatusSerializer,
    }
    audience_lookups = {}
    # action_querysets = {
    #     "list": Task.objects.filter(parent__isnull=True).annotate(
    #         subtask_count=Count("subtasks")
    #     )
    # }
    filterset_class = TaskFilterSet

    audience_lookups = {
        UserRoleChoices.PROJECT_MANAGER: lambda user: Q(assignee=user)
        | Q(assigned_by=user),
        UserRoleChoices.DESIGN_LEAD: lambda user: Q(assignee=user)
        | Q(assigned_by=user),
        UserRoleChoices.PRODUCTION_LEAD: lambda user: Q(assignee=user)
        | Q(assigned_by=user),
        UserRoleChoices.JR_DESIGNER: lambda user: Q(assignee=user),
        UserRoleChoices.JR_PRODUCTION: lambda user: Q(assignee=user),
    }

    @decorators.action(methods=["get"], detail=False, url_path="summary")
    def get_task_summary(self, request, *args, **kwargs):
        data = Task.objects.filter(parent__isnull=True).aggregate(
            count_total=Count("id"),
            count_pending=Count("id", filter=Q(status=TaskStatusChoices.PENDING)),
            count_completed=Count("id", filter=Q(status=TaskStatusChoices.COMPLETED)),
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
        qs = TaskAssetFilterSet(
            data=request.data,
            queryset=TaskAsset.objects.filter(task=pk),
        ).qs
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
