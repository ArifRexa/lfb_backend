from django.shortcuts import render
from rest_framework import decorators, response

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from project.ai.generate_tasks import generate_tasks_for_project
from project.filters import ProjectFilterSet
from project.models import Project, SubTask, Task
from project.serializers import (
    ProjectSerializer,
    TaskAssignmentSerializer,
    TaskSerializer,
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
    queryset = Task.objects.all()
    serializer_class = TaskSerializer
    action_serializers = {
        "assign_user": TaskAssignmentSerializer,
    }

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
