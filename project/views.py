from django.shortcuts import render
from rest_framework import decorators, response, status

from app.utils.views import AudienceFilterFn, BaseModelViewSet
from library.serializers import AssetSerializer
from ai_agents.agents import generate_tasks_for_project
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

        if not result.get('success'):
            return response.Response(
                {
                    'success': False,
                    'error': result.get('error', 'Failed to generate tasks'),
                    'details': result.get('traceback', '')
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # Get the created tasks from the database
        task_ids = result.get('metrics', {}).get('tasks_created_ids', [])
        tasks = Task.objects.filter(id__in=task_ids).select_related('project', 'assignee')

        # Serialize and paginate
        page = self.paginate_queryset(tasks)
        serializer = TaskSerializer(page, many=True)

        # Build enhanced response
        response_data = serializer.data

        # Add metadata about the generation process
        if not page:
            # If not paginated, return all data with metadata
            return response.Response({
                'success': True,
                'tasks': response_data,
                'agent_summary': result.get('output', ''),
                'metrics': result.get('metrics', {}),
            })

        # If paginated, use standard pagination response but add extra fields
        paginated_response = self.get_paginated_response(response_data)
        paginated_response.data['success'] = True
        paginated_response.data['agent_summary'] = result.get('output', '')
        paginated_response.data['metrics'] = result.get('metrics', {})

        return paginated_response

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
