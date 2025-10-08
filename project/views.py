from django.shortcuts import render
from rest_framework import decorators

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from project.ai.generate_tasks import generate_tasks_for_project
from project.filters import ProjectFilterSet
from project.models import Project, Task
from project.serializers import ProjectSerializer, TaskSerializer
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
