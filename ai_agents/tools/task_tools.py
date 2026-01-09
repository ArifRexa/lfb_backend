"""
LangChain tools for Task model operations.
"""
from typing import Any, Dict, List, Optional, Type
from datetime import datetime
import re
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from django.utils import timezone
from asgiref.sync import sync_to_async
from ai_agents.utils import clean_html
from project.models import Task, Project
from project.constants import TaskStatusChoices
from user.models import User
from user.constants import UserRoleChoices


def map_role_to_user(role_name: str) -> Optional[User]:
    """
    Map friendly role name to a User with that role.

    Args:
        role_name: Human-friendly role name (e.g., "Designer", "Project Manager")

    Returns:
        First active User with matching role, or None
    """
    if not role_name:
        return None

    role_lower = role_name.lower().strip()

    # Mapping of friendly names to UserRoleChoices
    role_mappings = {
        'project manager': UserRoleChoices.PROJECT_MANAGER,
        'pm': UserRoleChoices.PROJECT_MANAGER,
        'manager': UserRoleChoices.PROJECT_MANAGER,

        'designer': UserRoleChoices.DESIGN_LEAD,  # Default to lead
        'design lead': UserRoleChoices.DESIGN_LEAD,
        'lead designer': UserRoleChoices.DESIGN_LEAD,
        'senior designer': UserRoleChoices.DESIGN_LEAD,

        'junior designer': UserRoleChoices.JR_DESIGNER,
        'jr designer': UserRoleChoices.JR_DESIGNER,

        'production': UserRoleChoices.PRODUCTION_LEAD,
        'production lead': UserRoleChoices.PRODUCTION_LEAD,
        'production manager': UserRoleChoices.PRODUCTION_LEAD,

        'junior production': UserRoleChoices.JR_PRODUCTION,
        'jr production': UserRoleChoices.JR_PRODUCTION,

        'photographer': UserRoleChoices.PHOTOGRAPHER_LEAD,
        'lead photographer': UserRoleChoices.PHOTOGRAPHER_LEAD,

        'junior photographer': UserRoleChoices.JR_PHOTOGRAPHER,
        'jr photographer': UserRoleChoices.JR_PHOTOGRAPHER,
    }

    user_role = role_mappings.get(role_lower)
    if not user_role:
        return None

    # Find first active user with this role
    try:
        return User.objects.filter(
            role=user_role.value,
            is_active=True,
            access_halt_reason=""
        ).first()
    except Exception:
        return None


class CreateTaskInput(BaseModel):
    """Input schema for CreateTaskTool."""
    project_id: int = Field(description="ID of the project this task belongs to")
    name: str = Field(description="Name/title of the task")
    description: str = Field(default="", description="Detailed description of the task in html format (inside <p> tags).")
    priority: int = Field(default=3, description="Priority level (1=highest, 5=lowest)")
    due_at: Optional[str] = Field(default=None, description="Due date/time in ISO format (YYYY-MM-DD HH:MM:SS)")
    status: str = Field(default="awaiting_approval",
                        description="Task status (ignored - always set to 'awaiting_approval' for PM review)")
    parent_task_id: Optional[int] = Field(default=None, description="ID of the parent task if this is a subtask")
    depends_on_task_id: Optional[int] = Field(
        default=None,
        description="ID of task that must be completed before this task can start"
    )
    dependent_status: Optional[str] = Field(
        default="completed",
        description="Status the dependent task must reach: completed, approved, submitted, review, etc."
    )
    role: Optional[str] = Field(
        default=None,
        description="Optional role for auto-assignment (e.g., 'Designer', 'Project Manager', 'Production Lead'). If provided, task will be auto-assigned to first available user with this role."
    )


class CreateTaskTool(BaseTool):
    """
    Tool to create a new task for a project.
    Use this when you identify new work that needs to be done based on Slack messages or other sources.
    """
    name: str = "create_task"
    description: str = """
    Create a new task for a project.
    Use this when you identify new work that needs to be done based on conversations or requirements.
    The task will be marked as AI-generated and ALWAYS set to 'awaiting_approval' status for PM review.
    Note: The status parameter is ignored - all AI-generated tasks require PM approval before work begins.
    Returns: The created task details including the task ID.
    """
    args_schema: Type[BaseModel] = CreateTaskInput

    def _run(
            self,
            project_id: int,
            name: str,
            description: str = "",
            priority: int = 3,
            due_at: Optional[str] = None,
            status: str = "awaiting_approval",
            parent_task_id: Optional[int] = None,
            depends_on_task_id: Optional[int] = None,
            dependent_status: Optional[str] = "completed",
            role: Optional[str] = None
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._create_task_sync(project_id, name, description, priority, due_at, status, parent_task_id, depends_on_task_id, dependent_status, role)

    async def _arun(
            self,
            project_id: int,
            name: str,
            description: str = "",
            priority: int = 3,
            due_at: Optional[str] = None,
            status: str = "awaiting_approval",
            parent_task_id: Optional[int] = None,
            depends_on_task_id: Optional[int] = None,
            dependent_status: Optional[str] = "completed",
            role: Optional[str] = None
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._create_task_sync)(project_id, name, description, priority, due_at, status,
                                                           parent_task_id, depends_on_task_id, dependent_status, role)

    def _create_task_sync(
            self,
            project_id: int,
            name: str,
            description: str = "",
            priority: int = 3,
            due_at: Optional[str] = None,
            status: str = "awaiting_approval",
            parent_task_id: Optional[int] = None,
            depends_on_task_id: Optional[int] = None,
            dependent_status: Optional[str] = "completed",
            role: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the tool."""
        # ENFORCE: All AI-generated tasks MUST have awaiting_approval status
        # This ensures PM reviews all AI-generated tasks before work begins
        # The status parameter from LLM is ignored for safety
        enforced_status = TaskStatusChoices.AWAITING_APPROVAL

        try:
            # Validate project exists
            project = Project.objects.get(id=project_id)

            # Validate parent task if provided
            parent_task = None
            if parent_task_id:
                try:
                    parent_task = Task.objects.get(id=parent_task_id)
                except Task.DoesNotExist:
                    return {'error': f'Parent task with ID {parent_task_id} not found'}

            # Validate depends_on task if provided (NEW!)
            depends_on_task = None
            if depends_on_task_id:
                try:
                    depends_on_task = Task.objects.get(id=depends_on_task_id)
                except Task.DoesNotExist:
                    return {'error': f'Depends on task with ID {depends_on_task_id} not found'}

            # Parse due_at if provided
            due_at_parsed = None
            if due_at:
                try:
                    due_at_parsed = datetime.fromisoformat(due_at.replace('Z', '+00:00'))
                except ValueError:
                    return {'error': f'Invalid due_at format: {due_at}. Use ISO format (YYYY-MM-DD HH:MM:SS)'}

            # Auto-assign based on role if provided
            assignee = None
            if role:
                assignee = map_role_to_user(role)

            # Create task with enforced awaiting_approval status
            task = Task.objects.create(
                project=project,
                name=name,
                description=description,
                priority=priority,
                due_at=due_at_parsed,
                status=enforced_status,  # Always awaiting_approval for PM review
                parent=parent_task,
                depends_on=depends_on_task,
                dependent_status=dependent_status or "completed",
                assignee=assignee,  # Auto-assign if role provided
                is_ai_generated=True,  # Mark as AI-generated
            )

            result = {
                'success': True,
                'task_id': task.id,
                'name': task.name,
                'status': task.status,
                'status_note': 'Status set to awaiting_approval (PM must approve before work begins)',
                'project': project.name,
                'created_at': str(task.created_at),
                'message': f'Task "{name}" created successfully for project "{project.name}" (awaiting PM approval)'
            }

            if parent_task:
                result['parent_task'] = parent_task.name
                result['message'] = f'Subtask "{name}" created successfully under task "{parent_task.name}" (awaiting PM approval)'

            if depends_on_task:
                result['depends_on'] = {
                    'task_id': depends_on_task.id,
                    'task_name': depends_on_task.name,
                    'required_status': dependent_status
                }
                result['message'] += f' (Depends on: {depends_on_task.name} reaching {dependent_status} status)'

            if assignee:
                result['assigned_to'] = {
                    'user_id': assignee.id,
                    'name': assignee.name,
                    'role': assignee.get_role_display()
                }
                result['message'] += f' (Auto-assigned to: {assignee.name} - {assignee.get_role_display()})'

            return result

        except Project.DoesNotExist:
            return {'error': f'Project with ID {project_id} not found'}
        except Exception as e:
            return {'error': f'Failed to create task: {str(e)}'}


class UpdateTaskInput(BaseModel):
    """Input schema for UpdateTaskTool."""
    task_id: int = Field(description="ID of the task to update")
    name: Optional[str] = Field(default=None, description="New name for the task")
    description: Optional[str] = Field(default=None, description="New description in html format (inside <p> tags)")
    priority: Optional[int] = Field(default=None, description="New priority (1-5)")
    due_at: Optional[str] = Field(default=None, description="New due date in ISO format")


class UpdateTaskTool(BaseTool):
    """
    Tool to update an existing task's details.
    Use this when task information needs to be modified based on new information.
    """
    name: str = "update_task"
    description: str = """
    Update an existing task's details (name, description, priority, due date).
    Use this when you need to modify task information based on new requirements or changes.
    Only provide the fields you want to update.
    Returns: Updated task details.
    """
    args_schema: Type[BaseModel] = UpdateTaskInput

    def _run(
            self,
            task_id: int,
            name: Optional[str] = None,
            description: Optional[str] = None,
            priority: Optional[int] = None,
            due_at: Optional[str] = None
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._update_task_sync(task_id, name, description, priority, due_at)

    async def _arun(
            self,
            task_id: int,
            name: Optional[str] = None,
            description: Optional[str] = None,
            priority: Optional[int] = None,
            due_at: Optional[str] = None
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._update_task_sync)(task_id, name, description, priority, due_at)

    def _update_task_sync(
            self,
            task_id: int,
            name: Optional[str] = None,
            description: Optional[str] = None,
            priority: Optional[int] = None,
            due_at: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            task = Task.objects.get(id=task_id)

            # Store suggestions in shadow fields instead of directly updating
            suggested_fields = []

            if name is not None:
                task.ai_suggested_name = name
                suggested_fields.append('name')

            if description is not None:
                task.ai_suggested_description = description
                suggested_fields.append('description')

            if priority is not None:
                task.ai_suggested_priority = priority
                suggested_fields.append('priority')

            # Parse due_at if provided (still update directly as it's not in shadow fields)
            if due_at is not None:
                try:
                    task.due_at = datetime.fromisoformat(due_at.replace('Z', '+00:00'))
                    suggested_fields.append('due_at')
                except ValueError:
                    return {'error': f'Invalid due_at format: {due_at}'}

            # Mark as AI-generated and set suggestion status
            task.is_ai_generated = True

            # Only set to PENDING if we actually suggested changes
            if suggested_fields and any([name, description, priority is not None]):
                task.ai_suggestion_status = Task.AISuggestionStatus.PENDING
                task.ai_suggestion_created_at = timezone.now()
                task.status = TaskStatusChoices.AWAITING_APPROVAL

                # Build suggestion reason
                reason_parts = []
                if name:
                    reason_parts.append(f"Update task name to better reflect requirements")
                if description:
                    reason_parts.append(f"Enhanced description with more details")
                if priority is not None:
                    reason_parts.append(f"Adjusted priority based on task analysis")
                task.ai_suggestion_reason = ". ".join(reason_parts)

            task.save()

            # Clean HTML from descriptions for response
            description_clean = clean_html(task.description)
            suggested_description_clean = clean_html(task.ai_suggested_description) if task.ai_suggested_description else None

            return {
                'success': True,
                'task_id': task.id,
                'suggested_fields': suggested_fields,
                'current_data': {
                    'name': task.name,
                    'description': description_clean,
                    'status': task.status,
                    'priority': task.priority,
                    'due_at': str(task.due_at) if task.due_at else None,
                },
                'suggested_data': {
                    'name': task.ai_suggested_name if task.ai_suggested_name else None,
                    'description': suggested_description_clean,
                    'priority': task.ai_suggested_priority,
                    'reason': task.ai_suggestion_reason,
                } if suggested_fields else None,
                'message': f'AI suggestions created for task "{task.name}". Status changed to awaiting_approval for PM review.'
            }

        except Task.DoesNotExist:
            return {'error': f'Task with ID {task_id} not found'}
        except Exception as e:
            return {'error': f'Failed to update task: {str(e)}'}


class UpdateTaskStatusInput(BaseModel):
    """Input schema for UpdateTaskStatusTool."""
    task_id: int = Field(description="ID of the task to update")
    new_status: str = Field(
        description="New status: awaiting_approval, pending, in_progress, paused, completed, cancelled"
    )
    reason: Optional[str] = Field(
        default=None,
        description="Reason for status change (will be appended to description)"
    )


class UpdateTaskStatusTool(BaseTool):
    """
    Tool to update a task's status.
    Use this when task status needs to change based on progress or decisions.
    """
    name: str = "update_task_status"
    description: str = """
    Update a task's status based on progress or decisions.
    Use this when analysis of messages or data indicates a task should move to a different status.
    Available statuses: awaiting_approval, pending, in_progress, paused, completed, cancelled.
    You can provide a reason which will be logged in the task description.
    Returns: Updated status and task details.
    """
    args_schema: Type[BaseModel] = UpdateTaskStatusInput

    def _run(
            self,
            task_id: int,
            new_status: str,
            reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._update_status_sync(task_id, new_status, reason)

    async def _arun(
            self,
            task_id: int,
            new_status: str,
            reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._update_status_sync)(task_id, new_status, reason)

    def _update_status_sync(
            self,
            task_id: int,
            new_status: str,
            reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            task = Task.objects.get(id=task_id)

            # Validate status
            valid_statuses = [choice[0] for choice in TaskStatusChoices.choices]
            if new_status not in valid_statuses:
                return {
                    'error': f'Invalid status: {new_status}. Valid options: {", ".join(valid_statuses)}'
                }

            old_status = task.status
            task.status = new_status

            # Add reason to description if provided
            if reason:
                timestamp = timezone.now().strftime('%Y-%m-%d %H:%M:%S')
                status_note = f"\n\n[AI Agent - {timestamp}] Status changed from {old_status} to {new_status}: {reason}"
                task.description = (task.description or "") + status_note

            # Handle status-specific actions
            if new_status == TaskStatusChoices.IN_PROGRESS and not task.in_progress_at:
                task.in_progress_at = timezone.now()
            elif new_status == TaskStatusChoices.COMPLETED and not task.completed_at:
                task.completed_at = timezone.now()

            task.save()

            return {
                'success': True,
                'task_id': task.id,
                'task_name': task.name,
                'old_status': old_status,
                'new_status': new_status,
                'reason': reason,
                'message': f'Task "{task.name}" status changed from {old_status} to {new_status}'
            }

        except Task.DoesNotExist:
            return {'error': f'Task with ID {task_id} not found'}
        except Exception as e:
            return {'error': f'Failed to update task status: {str(e)}'}


class GetTaskDetailsInput(BaseModel):
    """Input schema for GetTaskDetailsTool."""
    task_id: int = Field(description="ID of the task to retrieve")


class GetTaskDetailsTool(BaseTool):
    """
    Tool to get detailed information about a specific task.
    """
    name: str = "get_task_details"
    description: str = """
    Get detailed information about a specific task by its ID.
    Returns comprehensive task details including time tracking, assignee, and history.
    """
    args_schema: Type[BaseModel] = GetTaskDetailsInput

    def _run(self, task_id: int) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._fetch_task_details_sync(task_id)

    async def _arun(self, task_id: int) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._fetch_task_details_sync)(task_id)

    def _fetch_task_details_sync(self, task_id: int) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            task = Task.objects.select_related(
                'project', 'assignee', 'assigned_by', 'parent'
            ).prefetch_related('subtasks').get(id=task_id)

            print(f"Task: {task.name}")

            # Clean HTML from description
            description_clean = clean_html(task.description)

            # Get subtasks
            subtasks = []
            for subtask in task.subtasks.all():
                subtasks.append({
                    'id': subtask.id,
                    'name': subtask.name,
                    'status': subtask.status,
                    'description': clean_html(subtask.description)[:200],
                    'priority': subtask.priority,
                    'assignee': {
                        'id': subtask.assignee.id,
                        'name': subtask.assignee.name,
                    } if subtask.assignee else None,
                    'created_at': str(subtask.created_at),
                })

            result = {
                'id': task.id,
                'name': task.name,
                'description': description_clean,
                'status': task.status,
                'priority': task.priority,
                'project': {
                    'id': task.project.id,
                    'name': task.project.name,
                    'status': task.project.status,
                },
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
                'completed_at': str(task.completed_at) if task.completed_at else None,
                'is_active': task.is_active,
                'is_ai_generated': task.is_ai_generated,
                'subtasks': subtasks,
                'subtask_count': len(subtasks),
                'created_at': str(task.created_at),
                'updated_at': str(task.updated_at),
            }

            # Include parent task info if this is a subtask
            if task.parent:
                result['parent_task'] = {
                    'id': task.parent.id,
                    'name': task.parent.name,
                    'status': task.parent.status,
                }

            # Include dependency info if this task depends on another
            if task.depends_on:
                result['depends_on'] = {
                    'task_id': task.depends_on.id,
                    'task_name': task.depends_on.name,
                    'task_description': clean_html(task.depends_on.description)[:200],
                    'required_status': task.dependent_status,
                }
            return result

        except Task.DoesNotExist:
            return {'error': f'Task with ID {task_id} not found'}
