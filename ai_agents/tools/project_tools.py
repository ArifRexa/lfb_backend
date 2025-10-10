"""
LangChain tools for Project model operations.
"""
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool

from project.models import Project, Task
from project.constants import ProjectStatusChoices


class GetActiveProjectsInput(BaseModel):
    """Input schema for GetActiveProjectsTool."""
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter projects by status. Options: pending, owner_approved, in_progress, review, revision, approved, completed, cancelled"
    )
    limit: int = Field(
        default=50,
        description="Maximum number of projects to return"
    )


class GetActiveProjectsTool(BaseTool):
    """
    Tool to get active projects from the database.
    Returns project details including ID, name, status, client, and description.
    """
    name: str = "get_active_projects"
    description: str = """
    Get a list of active projects from the database.
    Use this to find projects that need attention or analysis.
    You can filter by status (in_progress, review, etc.) or get all active projects.
    Returns: List of projects with id, name, status, client_name, description, and task_count.
    """
    args_schema: Type[BaseModel] = GetActiveProjectsInput

    def _run(self, status_filter: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Execute the tool."""
        queryset = Project.objects.filter(is_active=True).select_related('client')

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Get projects with task count
        projects = []
        for project in queryset[:limit]:
            projects.append({
                'id': project.id,
                'name': project.name,
                'status': project.status,
                'client_name': project.client.name if project.client else 'Unknown',
                'client_id': project.client.id if project.client else None,
                'description': project.description[:200] if project.description else '',
                'priority': project.priority,
                'complexity': project.complexity,
                'start_date': str(project.start_date) if project.start_date else None,
                'est_end_date': str(project.est_end_date) if project.est_end_date else None,
                'task_count': project.tasks.count(),
                'created_at': str(project.created_at),
            })

        return projects

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class GetProjectDetailsInput(BaseModel):
    """Input schema for GetProjectDetailsTool."""
    project_id: int = Field(description="ID of the project to retrieve")


class GetProjectDetailsTool(BaseTool):
    """
    Tool to get detailed information about a specific project.
    """
    name: str = "get_project_details"
    description: str = """
    Get detailed information about a specific project by its ID.
    Returns comprehensive project details including tasks, dates, and status history.
    """
    args_schema: Type[BaseModel] = GetProjectDetailsInput

    def _run(self, project_id: int) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            project = Project.objects.select_related('client').get(id=project_id)

            return {
                'id': project.id,
                'name': project.name,
                'status': project.status,
                'description': project.description,
                'brief': project.brief,
                'client': {
                    'id': project.client.id,
                    'name': project.client.name,
                    'email': project.client.email,
                } if project.client else None,
                'priority': project.priority,
                'complexity': project.complexity,
                'work_type': project.work_type,
                'start_date': str(project.start_date) if project.start_date else None,
                'est_end_date': str(project.est_end_date) if project.est_end_date else None,
                'desired_due_date': str(project.desired_due_date) if project.desired_due_date else None,
                'additional_details': project.additional_details,
                'created_at': str(project.created_at),
                'updated_at': str(project.updated_at),
            }
        except Project.DoesNotExist:
            return {'error': f'Project with ID {project_id} not found'}

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")


class GetProjectTasksInput(BaseModel):
    """Input schema for GetProjectTasksTool."""
    project_id: int = Field(description="ID of the project")
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter tasks by status: awaiting_approval, pending, in_progress, paused, completed, cancelled"
    )


class GetProjectTasksTool(BaseTool):
    """
    Tool to get all tasks for a specific project.
    """
    name: str = "get_project_tasks"
    description: str = """
    Get all tasks associated with a specific project.
    Returns task details including status, assignee, time tracking, and priority.
    Use this to analyze what work is being done or needs to be done for a project.
    """
    args_schema: Type[BaseModel] = GetProjectTasksInput

    def _run(self, project_id: int, status_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Execute the tool."""
        try:
            queryset = Task.objects.filter(project_id=project_id).select_related('assignee', 'assigned_by')

            if status_filter:
                queryset = queryset.filter(status=status_filter)

            tasks = []
            for task in queryset:
                tasks.append({
                    'id': task.id,
                    'name': task.name,
                    'description': task.description,
                    'status': task.status,
                    'priority': task.priority,
                    'assignee': {
                        'id': task.assignee.id,
                        'name': task.assignee.name,
                        'email': task.assignee.email,
                    } if task.assignee else None,
                    'assigned_by': {
                        'id': task.assigned_by.id,
                        'name': task.assigned_by.name,
                    } if task.assigned_by else None,
                    'due_at': str(task.due_at) if task.due_at else None,
                    'started_at': str(task.started_at) if task.started_at else None,
                    'completed_at': str(task.completed_at) if task.completed_at else None,
                    'total_tracked_hours': round(task.total_tracked_hours, 2),
                    'is_active': task.is_active,
                    'is_ai_generated': task.is_ai_generated,
                    'created_at': str(task.created_at),
                    'updated_at': str(task.updated_at),
                })

            return tasks
        except Exception as e:
            return [{'error': str(e)}]

    async def _arun(self, *args, **kwargs):
        """Async version - not implemented."""
        raise NotImplementedError("Async not supported")
