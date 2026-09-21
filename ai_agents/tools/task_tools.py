"""
Enhanced Task Management Tools for AI Agents.

Provides comprehensive tools for:
- Searching tasks by name, status, assignee
- Getting task statistics and analytics
- Creating, updating, and managing tasks
"""

import logging
from typing import Any, Dict, Optional, Type
from datetime import datetime
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from django.utils import timezone
from asgiref.sync import sync_to_async
from django.db.models import Q

logger = logging.getLogger(__name__)
from ai_agents.utils import clean_html
from ai_agents.tools._scope import scope_queryset_for_user, client_owns, get_acting_user
from project.models import Task, Project, TaskComment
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
        "project manager": UserRoleChoices.PROJECT_MANAGER,
        "pm": UserRoleChoices.PROJECT_MANAGER,
        "manager": UserRoleChoices.PROJECT_MANAGER,
        "designer": UserRoleChoices.DESIGN_LEAD,  # Default to lead
        "design lead": UserRoleChoices.DESIGN_LEAD,
        "lead designer": UserRoleChoices.DESIGN_LEAD,
        "senior designer": UserRoleChoices.DESIGN_LEAD,
        "junior designer": UserRoleChoices.JR_DESIGNER,
        "jr designer": UserRoleChoices.JR_DESIGNER,
        "production": UserRoleChoices.PRODUCTION_LEAD,
        "production lead": UserRoleChoices.PRODUCTION_LEAD,
        "production manager": UserRoleChoices.PRODUCTION_LEAD,
        "junior production": UserRoleChoices.JR_PRODUCTION,
        "jr production": UserRoleChoices.JR_PRODUCTION,
        "photographer": UserRoleChoices.PHOTOGRAPHER_LEAD,
        "lead photographer": UserRoleChoices.PHOTOGRAPHER_LEAD,
        "junior photographer": UserRoleChoices.JR_PHOTOGRAPHER,
        "jr photographer": UserRoleChoices.JR_PHOTOGRAPHER,
    }

    user_role = role_mappings.get(role_lower)
    if not user_role:
        return None

    # Find first active user with this role
    try:
        return User.objects.filter(
            role=user_role.value, is_active=True, access_halt_reason=""
        ).first()
    except Exception:
        return None


class CreateTaskInput(BaseModel):
    """Input schema for CreateTaskTool."""

    project_id: int = Field(description="ID of the project this task belongs to")
    name: str = Field(description="Name/title of the task")
    description: str = Field(
        default="",
        description="Detailed description of the task in html format (inside <p> tags).",
    )
    priority: int = Field(default=3, description="Priority level (1=highest, 5=lowest)")
    due_at: Optional[str] = Field(
        default=None, description="Due date/time in ISO format (YYYY-MM-DD HH:MM:SS)"
    )
    status: str = Field(
        default="awaiting_approval",
        description="Task status (ignored - always set to 'awaiting_approval' for PM review)",
    )
    parent_task_id: Optional[int] = Field(
        default=None, description="ID of the parent task if this is a subtask"
    )
    depends_on_task_id: Optional[int] = Field(
        default=None,
        description="ID of task that must be completed before this task can start",
    )
    dependent_status: Optional[str] = Field(
        default="completed",
        description="Status the dependent task must reach: completed, approved, submitted, review, etc.",
    )
    role: Optional[str] = Field(
        default=None,
        description="Optional role for auto-assignment (e.g., 'Designer', 'Project Manager', 'Production Lead'). If provided, task will be auto-assigned to first available user with this role.",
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
        role: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._create_task_sync(
            project_id, name, description, priority, due_at,
            status, parent_task_id, depends_on_task_id, dependent_status, role,
        )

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
        role: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._create_task_sync)(
            project_id, name, description, priority, due_at,
            status, parent_task_id, depends_on_task_id, dependent_status, role,
        )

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
        role: Optional[str] = None,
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
                    return {"error": f"Parent task with ID {parent_task_id} not found"}

            # Validate depends_on task if provided (NEW!)
            depends_on_task = None
            if depends_on_task_id:
                try:
                    depends_on_task = Task.objects.get(id=depends_on_task_id)
                except Task.DoesNotExist:
                    return {
                        "error": f"Depends on task with ID {depends_on_task_id} not found"
                    }

            # Parse due_at if provided
            due_at_parsed = None
            if due_at:
                try:
                    due_at_parsed = datetime.fromisoformat(
                        due_at.replace("Z", "+00:00")
                    )
                except ValueError:
                    return {
                        "error": f"Invalid due_at format: {due_at}. Use ISO format (YYYY-MM-DD HH:MM:SS)"
                    }

            # Auto-assign: explicit role → inference from title/description → route_task
            assignee = None
            if role:
                assignee = map_role_to_user(role)
            else:
                from project.services.task_routing import infer_task_type, route_task
                inferred_type = infer_task_type(name, description)
                if inferred_type:
                    logger.debug(
                        "[CreateTaskTool] inferred task_type=%s from name=%r", inferred_type, name
                    )
                    assignee = route_task(inferred_type)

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
                assignee=assignee,
                is_ai_generated=True,
            )

            result = {
                "success": True,
                "task_id": task.id,
                "name": task.name,
                "status": task.status,
                "status_note": "Status set to awaiting_approval (PM must approve before work begins)",
                "project": project.name,
                "created_at": str(task.created_at),
                "message": f'Task "{name}" created successfully for project "{project.name}" (awaiting PM approval)',
            }

            if parent_task:
                result["parent_task"] = parent_task.name
                result["message"] = (
                    f'Subtask "{name}" created successfully under task "{parent_task.name}" (awaiting PM approval)'
                )

            if depends_on_task:
                result["depends_on"] = {
                    "task_id": depends_on_task.id,
                    "task_name": depends_on_task.name,
                    "required_status": dependent_status,
                }
                result["message"] += (
                    f" (Depends on: {depends_on_task.name} reaching {dependent_status} status)"
                )

            if assignee:
                result["assigned_to"] = {
                    "user_id": assignee.id,
                    "name": assignee.name,
                    "role": assignee.get_role_display(),
                }
                result["message"] += (
                    f" (Auto-assigned to: {assignee.name} - {assignee.get_role_display()})"
                )

            return result

        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}
        except Exception as e:
            return {"error": f"Failed to create task: {str(e)}"}


class UpdateTaskInput(BaseModel):
    """Input schema for UpdateTaskTool."""

    task_id: int = Field(description="ID of the task to update")
    name: Optional[str] = Field(default=None, description="New name for the task")
    description: Optional[str] = Field(
        default=None, description="New description in html format (inside <p> tags)"
    )
    priority: Optional[int] = Field(default=None, description="New priority (1-5)")
    due_at: Optional[str] = Field(
        default=None, description="New due date in ISO format"
    )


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
        due_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._update_task_sync(task_id, name, description, priority, due_at)

    async def _arun(
        self,
        task_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[int] = None,
        due_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._update_task_sync)(
            task_id, name, description, priority, due_at
        )

    def _update_task_sync(
        self,
        task_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[int] = None,
        due_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            task = Task.objects.get(id=task_id)

            # Store suggestions in shadow fields instead of directly updating
            suggested_fields = []

            if name is not None:
                task.ai_suggested_name = name
                suggested_fields.append("name")

            if description is not None:
                task.ai_suggested_description = description
                suggested_fields.append("description")

            if priority is not None:
                task.ai_suggested_priority = priority
                suggested_fields.append("priority")

            # Parse due_at if provided (still update directly as it's not in shadow fields)
            if due_at is not None:
                try:
                    task.due_at = datetime.fromisoformat(due_at.replace("Z", "+00:00"))
                    suggested_fields.append("due_at")
                except ValueError:
                    return {"error": f"Invalid due_at format: {due_at}"}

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
                    reason_parts.append(
                        f"Update task name to better reflect requirements"
                    )
                if description:
                    reason_parts.append(f"Enhanced description with more details")
                if priority is not None:
                    reason_parts.append(f"Adjusted priority based on task analysis")
                task.ai_suggestion_reason = ". ".join(reason_parts)

            task.save()

            # Clean HTML from descriptions for response
            description_clean = clean_html(task.description)
            suggested_description_clean = (
                clean_html(task.ai_suggested_description)
                if task.ai_suggested_description
                else None
            )

            return {
                "success": True,
                "task_id": task.id,
                "suggested_fields": suggested_fields,
                "current_data": {
                    "name": task.name,
                    "description": description_clean,
                    "status": task.status,
                    "priority": task.priority,
                    "due_at": str(task.due_at) if task.due_at else None,
                },
                "suggested_data": {
                    "name": task.ai_suggested_name if task.ai_suggested_name else None,
                    "description": suggested_description_clean,
                    "priority": task.ai_suggested_priority,
                    "reason": task.ai_suggestion_reason,
                }
                if suggested_fields
                else None,
                "message": f'AI suggestions created for task "{task.name}". Status changed to awaiting_approval for PM review.',
            }

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to update task: {str(e)}"}


class UpdateTaskStatusInput(BaseModel):
    """Input schema for UpdateTaskStatusTool."""

    task_id: int = Field(description="ID of the task to update")
    new_status: str = Field(
        description="New status: awaiting_approval, pending, in_progress, paused, completed, cancelled"
    )
    reason: Optional[str] = Field(
        default=None,
        description="Reason for status change (will be appended to description)",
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
        self, task_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._update_status_sync(task_id, new_status, reason)

    async def _arun(
        self, task_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._update_status_sync)(
            task_id, new_status, reason
        )

    def _update_status_sync(
        self, task_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            task = Task.objects.get(id=task_id)

            # Validate status
            valid_statuses = [choice[0] for choice in TaskStatusChoices.choices]
            if new_status not in valid_statuses:
                return {
                    "error": f"Invalid status: {new_status}. Valid options: {', '.join(valid_statuses)}"
                }

            old_status = task.status
            task.status = new_status

            if new_status == TaskStatusChoices.BLOCKED and reason:
                task._blocking_reason = reason

            # Add reason to description if provided
            if reason:
                timestamp = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
                status_note = f"\n\n[AI Agent - {timestamp}] Status changed from {old_status} to {new_status}: {reason}"
                task.description = (task.description or "") + status_note

            # Handle status-specific actions
            if new_status == TaskStatusChoices.IN_PROGRESS and not task.in_progress_at:
                task.in_progress_at = timezone.now()
            elif new_status == TaskStatusChoices.COMPLETED and not task.completed_at:
                task.completed_at = timezone.now()

            task.save()

            return {
                "success": True,
                "task_id": task.id,
                "task_name": task.name,
                "old_status": old_status,
                "new_status": new_status,
                "reason": reason,
                "message": f'Task "{task.name}" status changed from {old_status} to {new_status}',
            }

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to update task status: {str(e)}"}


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
            task = (
                Task.objects.select_related(
                    "project",
                    "assignee",
                    "assigned_by",
                    "parent",
                    "section",
                    "purchase_order",
                    "customer_order",
                    "billing",
                    "shipment",
                )
                .prefetch_related("subtasks")
                .get(id=task_id)
            )

            # Ensure CLIENT can only view tasks in their own projects
            denied = client_owns(task, client_path="project__client")
            if denied:
                return {"error": f"Task with ID {task_id} not found"}

            logger.debug("Task: %s", task.name)

            # Clean HTML from description
            description_clean = clean_html(task.description)

            # Get subtasks
            subtasks = []
            for subtask in task.subtasks.all():
                subtasks.append(
                    {
                        "id": subtask.id,
                        "name": subtask.name,
                        "status": subtask.status,
                        "description": clean_html(subtask.description)[:200],
                        "priority": subtask.priority,
                        "assignee": {
                            "id": subtask.assignee.id,
                            "name": subtask.assignee.name,
                        }
                        if subtask.assignee
                        else None,
                        "created_at": str(subtask.created_at),
                    }
                )

            result = {
                "id": task.id,
                "name": task.name,
                "description": description_clean,
                "status": task.status,
                "priority": task.priority,
                "project": {
                    "id": task.project.id,
                    "name": task.project.name,
                    "status": task.project.status,
                },
                "assignee": {
                    "id": task.assignee.id,
                    "name": task.assignee.name,
                    "email": task.assignee.email,
                }
                if task.assignee
                else None,
                "assigned_by": {
                    "id": task.assigned_by.id,
                    "name": task.assigned_by.name,
                }
                if task.assigned_by
                else None,
                "due_at": str(task.due_at) if task.due_at else None,
                "completed_at": str(task.completed_at) if task.completed_at else None,
                "is_active": task.is_active,
                "is_ai_generated": task.is_ai_generated,
                "is_billable": task.is_billable,
                "section": {
                    "id": task.section.id,
                    "name": task.section.name,
                }
                if task.section
                else None,
                "production_stage": task.production_stage or None,
                "production_stage_updated_at": str(task.production_stage_updated_at)
                if task.production_stage_updated_at
                else None,
                "purchase_order": {
                    "id": task.purchase_order.id,
                    "code": getattr(task.purchase_order, "code", None),
                    "status": getattr(task.purchase_order, "status", None),
                }
                if task.purchase_order
                else None,
                "customer_order": {
                    "id": task.customer_order.id,
                    "code": getattr(task.customer_order, "code", None),
                    "status": getattr(task.customer_order, "status", None),
                }
                if task.customer_order
                else None,
                "billing": {
                    "id": task.billing.id,
                    "status": getattr(task.billing, "status", None),
                }
                if task.billing
                else None,
                "shipment": {
                    "id": task.shipment.id,
                    "status": getattr(task.shipment, "status", None),
                }
                if task.shipment
                else None,
                "timer": {
                    "is_running": task.is_timer_running,
                    "elapsed_minutes": task.total_tracked_minutes(),
                    "is_billable": task.is_timer_billable,
                },
                "subtasks": subtasks,
                "subtask_count": len(subtasks),
                "created_at": str(task.created_at),
                "updated_at": str(task.updated_at),
            }

            # Include parent task info if this is a subtask
            if task.parent:
                result["parent_task"] = {
                    "id": task.parent.id,
                    "name": task.parent.name,
                    "status": task.parent.status,
                }

            # Include dependency info if this task depends on another
            if task.depends_on:
                result["depends_on"] = {
                    "task_id": task.depends_on.id,
                    "task_name": task.depends_on.name,
                    "task_description": clean_html(task.depends_on.description)[:200],
                    "required_status": task.dependent_status,
                }
            return result

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}


class AssignTaskInput(BaseModel):
    """Input schema for AssignTaskTool."""

    task_id: int = Field(description="ID of the task to assign")
    user_name: Optional[str] = Field(
        default=None,
        description="User name to search for (e.g., 'John Doe', 'Alice'). Will search for exact or partial match.",
    )
    role: Optional[str] = Field(
        default=None,
        description="Role name for auto-assignment (e.g., 'Designer', 'Project Manager', 'Production Lead'). If provided, task will be assigned to first available user with this role.",
    )
    user_id: Optional[int] = Field(
        default=None,
        description="Specific user ID to assign task to. Use if you know the exact user ID.",
    )


class AssignTaskTool(BaseTool):
    """
    Tool to assign a task to a user.
    Use this to delegate work to team members by name, role, or user ID.
    """

    name: str = "assign_task"
    description: str = """
    Assign a task to a user by name, role name, or user ID.
    You can assign by specifying:
    - user_name: Search for user by name (e.g., 'John Doe', 'Alice'). Will find exact or partial match.
    - role: Friendly role name (e.g., 'Designer', 'Project Manager', 'Production Lead') - will auto-assign to first available user with this role
    - user_id: Specific user ID if you know the exact person
    
    IMPORTANT: Search validates the user EXISTS first. If not found, returns error immediately (no approval needed).
    If found, returns user details for confirmation before assignment.
    Returns: User details if found, or error message if not found.
    """
    args_schema: Type[BaseModel] = AssignTaskInput

    def _run(
        self,
        task_id: int,
        user_name: Optional[str] = None,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._assign_task_sync(task_id, user_name, role, user_id)

    async def _arun(
        self,
        task_id: int,
        user_name: Optional[str] = None,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._assign_task_sync)(
            task_id, user_name, role, user_id
        )

    def _assign_task_sync(
        self,
        task_id: int,
        user_name: Optional[str] = None,
        role: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            # Get task
            task = Task.objects.select_related("assignee", "assigned_by").get(
                id=task_id
            )

            # STEP 1: Validate/Search for assignee FIRST (before any assignment)
            assignee = None
            if user_name:
                # Search by name (exact or partial match)
                user_query = User.objects.filter(is_active=True)
                # Try exact match first
                assignee = user_query.filter(name__iexact=user_name).first()
                # If no exact match, try partial match
                if not assignee:
                    assignee = user_query.filter(name__icontains=user_name).first()

                if not assignee:
                    return {
                        "error": f"No active user found with name: {user_name}",
                        "searched_for": "user_name",
                        "value": user_name,
                    }
            elif role:
                # Auto-map role to user
                assignee = map_role_to_user(role)
                if not assignee:
                    return {
                        "error": f"No active user found with role: {role}",
                        "searched_for": "role",
                        "value": role,
                    }
            elif user_id:
                # Use specific user ID
                try:
                    assignee = User.objects.get(id=user_id, is_active=True)
                except User.DoesNotExist:
                    return {
                        "error": f"Active user with ID {user_id} not found",
                        "searched_for": "user_id",
                        "value": user_id,
                    }
            else:
                return {
                    "error": "Either 'user_name', 'role', or 'user_id' must be provided"
                }

            # STEP 2: User found! Return user details for confirmation
            user_details = {
                "id": assignee.id,
                "name": assignee.name,
                "role": assignee.get_role_display(),
            }

            # Check if already assigned to same user
            if task.assignee and task.assignee.id == assignee.id:
                return {
                    "success": True,
                    "message": f"Task already assigned to {assignee.name}",
                    "task_id": task.id,
                    "task_name": task.name,
                    "assigned_to": user_details,
                    "status": "already_assigned",
                }

            # Store old assignee for response
            old_assignee = task.assignee

            # STEP 3: Assign task
            task.assignee = assignee
            task.save(update_fields=["assignee", "updated_at"])

            result = {
                "success": True,
                "task_id": task.id,
                "task_name": task.name,
                "assigned_to": user_details,
                "message": f'Task "{task.name}" assigned to {assignee.name} ({assignee.get_role_display()})',
                "status": "assigned",
            }

            if old_assignee:
                result["previously_assigned_to"] = {
                    "id": old_assignee.id,
                    "name": old_assignee.name,
                }
                result["message"] = (
                    f"Task reassigned from {old_assignee.name} to {assignee.name}"
                )

            return result

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to assign task: {str(e)}"}


class ToggleTaskTimerInput(BaseModel):
    """Input schema for ToggleTaskTimerTool."""

    task_id: int = Field(description="ID of the task")
    action: str = Field(
        description="Timer action: 'start' to start timer, 'stop' to stop timer, 'status' to check status"
    )
    note: Optional[str] = Field(
        default=None, description="Optional note for logging timer action"
    )


class ToggleTaskTimerTool(BaseTool):
    """
    Tool to manage task timer (start, stop, or check status).
    Use this to track time spent on tasks.
    """

    name: str = "toggle_task_timer"
    description: str = """
    Manage task timer with actions: 'start', 'stop', or 'status'.
    - 'start': Begins timer for this task
    - 'stop': Stops running timer and accumulates elapsed time
    - 'status': Returns current timer state and total elapsed time
    Returns: Timer state (is_running), timestamps, and duration information.
    """
    args_schema: Type[BaseModel] = ToggleTaskTimerInput

    def _run(
        self,
        task_id: int,
        action: str,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._toggle_timer_sync(task_id, action, note)

    async def _arun(
        self,
        task_id: int,
        action: str,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._toggle_timer_sync)(task_id, action, note)

    def _toggle_timer_sync(
        self,
        task_id: int,
        action: str,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute the tool."""
        from datetime import timedelta as td

        action_lower = action.lower().strip()
        valid_actions = ["start", "stop", "status"]

        if action_lower not in valid_actions:
            return {
                "error": f"Invalid action: {action}. Must be one of: {', '.join(valid_actions)}"
            }

        try:
            task = Task.objects.get(id=task_id)

            if action_lower == "start":
                if task.is_timer_running:
                    return {
                        "warning": "Timer already running for this task",
                        "is_running": True,
                        "started_at": str(task.timer_started_at),
                        "total_duration": str(task.timer_elapsed),
                    }

                # Start timer
                task.start_tracker()
                return {
                    "success": True,
                    "action": "started",
                    "is_running": task.is_timer_running,
                    "started_at": str(task.timer_started_at),
                    "total_duration": str(task.timer_elapsed),
                    "message": f'Timer started for task "{task.name}"',
                }

            elif action_lower == "stop":
                if not task.is_timer_running:
                    return {
                        "warning": "Timer is not currently running",
                        "is_running": False,
                        "total_duration": str(task.timer_elapsed),
                    }

                # Stop timer
                old_elapsed = task.timer_elapsed
                task.stop_tracker()
                new_elapsed = task.timer_elapsed
                elapsed_this_session = new_elapsed - old_elapsed

                return {
                    "success": True,
                    "action": "stopped",
                    "is_running": task.is_timer_running,
                    "total_duration": str(task.timer_elapsed),
                    "session_duration": str(elapsed_this_session),
                    "message": f"Timer stopped. Total time tracked: {str(task.timer_elapsed)}",
                }

            elif action_lower == "status":
                # Get current timer status
                now = timezone.now()
                current_duration = td()

                if task.is_timer_running and task.timer_started_at:
                    current_duration = now - task.timer_started_at

                combined_duration = task.timer_elapsed + current_duration

                # Convert to readable format
                def format_duration(duration):
                    total_seconds = int(duration.total_seconds())
                    hours = total_seconds // 3600
                    minutes = (total_seconds % 3600) // 60
                    return f"{hours}h {minutes}m"

                return {
                    "success": True,
                    "is_running": task.is_timer_running,
                    "started_at": str(task.timer_started_at)
                    if task.timer_started_at
                    else None,
                    "total_duration": str(task.timer_elapsed),
                    "current_duration": str(current_duration),
                    "combined_duration": str(combined_duration),
                    "total_minutes": int(combined_duration.total_seconds() // 60),
                    "formatted_duration": format_duration(combined_duration),
                    "message": f"Timer running since {task.timer_started_at}. Total: {format_duration(combined_duration)}"
                    if task.is_timer_running
                    else f"Timer stopped. Total time tracked: {format_duration(combined_duration)}",
                }

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to manage timer: {str(e)}"}


class AddTaskCommentInput(BaseModel):
    """Input schema for AddTaskCommentTool."""

    task_id: int = Field(description="ID of the task")
    comment: Optional[str] = Field(
        default=None,
        description="Comment text to add to task. If not provided, retrieves existing comments.",
    )
    include_history: bool = Field(
        default=False,
        description="Whether to include comment history in response",
    )


class AddTaskCommentTool(BaseTool):
    """
    Tool to add comments to tasks or retrieve existing comments.
    Use this for feedback, notes, and task communication.
    """

    name: str = "add_task_comment"
    description: str = """
    Add a comment to a task or retrieve existing comments.
    - Provide 'comment' text to add a new comment
    - Omit 'comment' to retrieve existing comments (up to 10 most recent)
    - Set 'include_history' to True to get full comment history
    Returns: For new comments, returns comment ID and timestamp. For retrieval, returns list of comments.
    """
    args_schema: Type[BaseModel] = AddTaskCommentInput

    def _run(
        self,
        task_id: int,
        comment: Optional[str] = None,
        include_history: bool = False,
    ) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._comment_sync(task_id, comment, include_history)

    async def _arun(
        self,
        task_id: int,
        comment: Optional[str] = None,
        include_history: bool = False,
    ) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._comment_sync)(
            task_id, comment, include_history
        )

    def _comment_sync(
        self,
        task_id: int,
        comment: Optional[str] = None,
        include_history: bool = False,
    ) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            # Verify task exists
            task = Task.objects.get(id=task_id)

            if comment:
                # Add new comment
                if not comment.strip():
                    return {"error": "Comment cannot be empty"}

                new_comment = TaskComment.objects.create(
                    task=task,
                    comment=comment.strip(),
                )

                return {
                    "success": True,
                    "action": "comment_added",
                    "comment_id": new_comment.id,
                    "comment_text": new_comment.comment,
                    "created_at": str(new_comment.created_at),
                    "message": f"Comment added to task '{task.name}'",
                }

            else:
                # Retrieve comments
                limit = None if include_history else 10
                comments_qs = (
                    TaskComment.objects.filter(task=task)
                    .select_related("created_by")
                    .order_by("-created_at")[:limit]
                )

                comments_list = [
                    {
                        "id": c.id,
                        "comment": c.comment,
                        "created_by": {
                            "id": c.created_by.id,
                            "name": c.created_by.name,
                        }
                        if c.created_by
                        else None,
                        "created_at": str(c.created_at),
                    }
                    for c in comments_qs
                ]

                return {
                    "success": True,
                    "action": "comments_retrieved",
                    "task_id": task.id,
                    "task_name": task.name,
                    "comment_count": comments_qs.count(),
                    "comments": comments_list,
                    "message": f"Retrieved {comments_qs.count()} comment(s) for task '{task.name}'",
                }

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to manage comment: {str(e)}"}


class GetTaskTimerStatusInput(BaseModel):
    """Input schema for GetTaskTimerStatusTool."""

    task_id: int = Field(description="ID of the task")


class GetTaskTimerStatusTool(BaseTool):
    """
    Tool to get current timer status for a task.
    Use this to check time tracking without modifying the timer.
    """

    name: str = "get_task_timer_status"
    description: str = """
    Get the current timer status for a task.
    Returns: Whether timer is running, elapsed time accumulated, and formatted duration.
    Use this to check time tracking state without stopping/starting the timer.
    """
    args_schema: Type[BaseModel] = GetTaskTimerStatusInput

    def _run(self, task_id: int) -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._get_status_sync(task_id)

    async def _arun(self, task_id: int) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._get_status_sync)(task_id)

    def _get_status_sync(self, task_id: int) -> Dict[str, Any]:
        """Execute the tool."""
        from datetime import timedelta as td

        try:
            task = Task.objects.get(id=task_id)

            now = timezone.now()
            current_duration = td()

            if task.is_timer_running and task.timer_started_at:
                current_duration = now - task.timer_started_at

            combined_duration = task.timer_elapsed + current_duration

            # Convert to readable format
            def format_duration(duration):
                total_seconds = int(duration.total_seconds())
                hours = total_seconds // 3600
                minutes = (total_seconds % 3600) // 60
                return f"{hours}h {minutes}m"

            return {
                "success": True,
                "task_id": task.id,
                "task_name": task.name,
                "is_running": task.is_timer_running,
                "started_at": str(task.timer_started_at)
                if task.timer_started_at
                else None,
                "accumulated_duration": str(task.timer_elapsed),
                "current_session_duration": str(current_duration),
                "total_duration": str(combined_duration),
                "total_minutes": int(combined_duration.total_seconds() // 60),
                "formatted_duration": format_duration(combined_duration),
                "message": f"Timer running since {task.timer_started_at}. Total: {format_duration(combined_duration)}"
                if task.is_timer_running
                else f"Timer stopped. Total time tracked: {format_duration(combined_duration)}",
            }

        except Task.DoesNotExist:
            return {"error": f"Task with ID {task_id} not found"}
        except Exception as e:
            return {"error": f"Failed to get timer status: {str(e)}"}


# =============================================================================
# TASK SEARCH & QUERY TOOLS
# =============================================================================


class SearchTasksInput(BaseModel):
    """Input schema for SearchTasksTool."""

    query: str = Field(
        default="",
        description=(
            "Search query - task name, project name, or project code. "
            "Pass empty string with assigned_to_me=True for 'show me my tasks'."
        ),
    )
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter by status: awaiting_approval, pending, in_progress, paused, completed, etc.",
    )
    assigned_to_me: bool = Field(
        default=False,
        description="If True, only return tasks assigned to the acting user.",
    )
    assignee_name: Optional[str] = Field(
        default=None,
        description=(
            "Filter by assignee name (partial match). Use for "
            "'what tasks is Ella working on?' after resolving the person."
        ),
    )
    assignee_id: Optional[int] = Field(
        default=None,
        description=(
            "Filter by the resolved team member's user ID. This is a USER ID, "
            "not a task ID. Prefer this after search_team_members returns a "
            "unique resolved_user."
        ),
    )
    due_this_week: bool = Field(
        default=False,
        description="If True, only return tasks due in the current calendar week (Mon–Sun).",
    )
    limit: int = Field(
        default=10, description="Maximum results to return (default 10, max 20)"
    )


class SearchTasksTool(BaseTool):
    """
    Search for tasks by name, project name, or project code.
    Use this to find specific tasks across all projects.
    """

    name: str = "search_tasks"
    description: str = """
    Search for tasks by name, project name, or project code.
    Returns a limited list of matching tasks (max 10-20).
    For "show me my tasks": pass query='' and assigned_to_me=True.
    For "tasks due this week": pass due_this_week=True (calendar Mon–Sun).
    For another person's tasks: resolve them with search_team_members, then pass
    assignee_id=resolved_user.id. Never pass a user ID to get_task_details.
    assignee_name is also supported and rejects ambiguous names.
    Use specific filters to narrow results.
    """
    args_schema: Type[BaseModel] = SearchTasksInput

    def _run(
        self,
        query: str = "",
        status_filter: Optional[str] = None,
        assigned_to_me: bool = False,
        assignee_name: Optional[str] = None,
        assignee_id: Optional[int] = None,
        due_this_week: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._search_tasks_sync(
            query,
            status_filter,
            assigned_to_me,
            assignee_name,
            assignee_id,
            due_this_week,
            min(limit, 20),
        )

    async def _arun(
        self,
        query: str = "",
        status_filter: Optional[str] = None,
        assigned_to_me: bool = False,
        assignee_name: Optional[str] = None,
        assignee_id: Optional[int] = None,
        due_this_week: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._search_tasks_sync)(
            query,
            status_filter,
            assigned_to_me,
            assignee_name,
            assignee_id,
            due_this_week,
            min(limit, 20),
        )

    def _search_tasks_sync(
        self,
        query: str = "",
        status_filter: Optional[str] = None,
        assigned_to_me: bool = False,
        assignee_name: Optional[str] = None,
        assignee_id: Optional[int] = None,
        due_this_week: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """Execute task search - returns concise results."""
        from datetime import timedelta
        from django.utils import timezone

        queryset = Task.objects.select_related("project", "assignee").filter(
            parent__isnull=True  # Only parent tasks
        )
        queryset = scope_queryset_for_user(queryset, client_path="project__client")

        q = (query or "").strip()
        if q:
            search_q = (
                Q(name__icontains=q)
                | Q(project__name__icontains=q)
                | Q(project__code__icontains=q)
            )
            queryset = queryset.filter(search_q)

        assignee_filters = sum(
            bool(value) for value in (assigned_to_me, assignee_name, assignee_id)
        )
        if assignee_filters > 1:
            return {
                "error": (
                    "Pass exactly one assignee filter: assigned_to_me, "
                    "assignee_name, or assignee_id."
                )
            }

        resolved_assignee = None
        if assigned_to_me:
            acting = get_acting_user()
            if acting is None:
                return {"error": "No acting user — cannot filter assigned_to_me."}
            queryset = queryset.filter(assignee_id=acting.id)
            resolved_assignee = acting

        if assignee_name:
            from ai_agents.tools.team_tools import resolve_staff_user

            assignee, error, candidates = resolve_staff_user(user_name=assignee_name)
            if error:
                result: Dict[str, Any] = {"error": error}
                if candidates:
                    result["candidates"] = candidates
                return result
            queryset = queryset.filter(assignee_id=assignee.id)
            resolved_assignee = assignee

        if assignee_id is not None:
            from ai_agents.tools.team_tools import resolve_staff_user

            assignee, error, _ = resolve_staff_user(user_id=assignee_id)
            if error:
                return {"error": error}
            queryset = queryset.filter(assignee_id=assignee.id)
            resolved_assignee = assignee

        if due_this_week:
            today = timezone.now().date()
            week_start = today - timedelta(days=today.weekday())
            week_end = week_start + timedelta(days=6)
            queryset = queryset.filter(
                due_at__date__gte=week_start,
                due_at__date__lte=week_end,
            )

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total_count = queryset.count()

        tasks = []
        for task in queryset.order_by("-created_at")[:limit]:
            tasks.append(
                {
                    "id": task.id,
                    "name": task.name[:60],  # Truncate
                    "status": task.status,
                    "priority": task.priority,
                    "project_name": task.project.name[:30] if task.project else None,
                    "project_code": task.project.code if task.project else None,
                    "assignee_id": task.assignee_id,
                    "assignee": task.assignee.name if task.assignee else None,
                    "due_at": str(task.due_at.date()) if task.due_at else None,
                }
            )

        if not tasks:
            label = q or (
                "my tasks" if assigned_to_me else
                "tasks due this week" if due_this_week else
                "tasks"
            )
            result = {"message": f"No tasks found matching '{label}'", "count": 0}
            if resolved_assignee is not None:
                result["resolved_assignee"] = {
                    "id": resolved_assignee.id,
                    "name": resolved_assignee.name,
                    "email": resolved_assignee.email,
                }
            return result

        result = {
            "query": q,
            "assigned_to_me": assigned_to_me,
            "due_this_week": due_this_week,
            "total_matches": total_count,
            "showing": len(tasks),
            "tasks": tasks,
        }
        if resolved_assignee is not None:
            result["resolved_assignee"] = {
                "id": resolved_assignee.id,
                "name": resolved_assignee.name,
                "email": resolved_assignee.email,
            }
        return result


class GetTasksByProjectInput(BaseModel):
    """Input schema for GetTasksByProjectTool."""

    project_identifier: str = Field(
        description="Project ID, code, or name to find tasks for"
    )
    status_filter: Optional[str] = Field(
        default=None, description="Filter by task status"
    )
    include_subtasks: bool = Field(
        default=False, description="Include subtasks in results"
    )
    limit: int = Field(
        default=10, description="Maximum number of tasks to return (default 10)"
    )


class GetTasksByProjectTool(BaseTool):
    """
    Get tasks for a specific project with summary statistics.
    Use this when user asks about tasks for a particular project.
    """

    name: str = "get_tasks_by_project"
    description: str = """
    Get task SUMMARY for a specific project by ID, code, or name.
    Returns: Task count summary by status, plus a sample of recent tasks (max 10).
    For detailed task lists, use search_tasks with specific filters.
    """
    args_schema: Type[BaseModel] = GetTasksByProjectInput

    def _run(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return self._get_tasks_sync(
            project_identifier, status_filter, include_subtasks, limit
        )

    async def _arun(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_tasks_sync)(
            project_identifier, status_filter, include_subtasks, limit
        )

    def _get_tasks_sync(
        self,
        project_identifier: str,
        status_filter: Optional[str] = None,
        include_subtasks: bool = False,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """Execute task lookup - returns summary + limited sample."""
        # Find project by ID, code, or name
        project = None
        qs_base = Project.objects.select_related("client")

        # Try as ID first
        if project_identifier.isdigit():
            project = qs_base.filter(id=int(project_identifier)).first()

        # Try as code
        if not project:
            project = qs_base.filter(code__iexact=project_identifier).first()

        # Try as name (partial match)
        if not project:
            project = qs_base.filter(name__icontains=project_identifier).first()

        if not project:
            return {"error": f"Project not found with identifier: {project_identifier}"}

        # Ensure CLIENT can only see tasks for their own projects
        denied = client_owns(project, client_path="client")
        if denied:
            return {"error": f"Project not found with identifier: {project_identifier}"}

        # Get all tasks for counting
        all_tasks = Task.objects.filter(project=project)
        main_tasks = all_tasks.filter(parent__isnull=True)
        subtasks = all_tasks.filter(parent__isnull=False)

        # Build status summary for main tasks
        status_summary = {}
        for status, label in TaskStatusChoices.choices:
            if status == TaskStatusChoices.ARCHIVED:
                continue
            count = main_tasks.filter(status=status).count()
            if count > 0:
                status_summary[label] = count

        # Get limited sample of tasks
        queryset = main_tasks if not include_subtasks else all_tasks
        queryset = queryset.select_related("assignee")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Only get limited sample
        sample_tasks = []
        for task in queryset.order_by("-created_at")[:limit]:
            sample_tasks.append(
                {
                    "id": task.id,
                    "name": task.name[:50],  # Truncate name
                    "status": task.status,
                    "priority": task.priority,
                    "assignee": task.assignee.name if task.assignee else None,
                }
            )

        ctx: Dict[str, Any] = {
            "project": {
                "id": project.id,
                "name": project.name,
                "code": project.code,
                "status": project.status,
            }
        }
        if hasattr(project, "client") and project.client:
            ctx["project"]["client_id"] = project.client_id
            ctx["project"]["client_name"] = project.client.name
            ctx["client"] = {
                "id": project.client.id,
                "name": project.client.name,
                "code": project.client.code,
            }

        return {
            "project": {
                "id": project.id,
                "name": project.name,
                "code": project.code,
            },
            "summary": {
                "total_tasks": all_tasks.count(),
                "main_tasks": main_tasks.count(),
                "subtasks": subtasks.count(),
                "status_breakdown": status_summary,
            },
            "sample_tasks": sample_tasks,
            "note": f"Showing {len(sample_tasks)} of {main_tasks.count()} main tasks. Use search_tasks for specific queries.",
            "_context_update": ctx,
        }


class GetTaskStatsInput(BaseModel):
    """Input schema for GetTaskStatsTool."""

    project_id: Optional[int] = Field(
        default=None,
        description="Optional project ID to get stats for specific project",
    )


class GetTaskStatsTool(BaseTool):
    """
    Get task statistics and analytics.
    Use this to provide task overview and metrics.
    """

    name: str = "get_task_stats"
    description: str = """
    Get task statistics - total counts, status breakdown, alerts.
    Can filter by project_id. Returns concise summary only.
    """
    args_schema: Type[BaseModel] = GetTaskStatsInput

    def _run(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_stats_sync(project_id)

    async def _arun(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_stats_sync)(project_id)

    def _get_stats_sync(self, project_id: Optional[int] = None) -> Dict[str, Any]:
        """Execute stats gathering - concise."""
        now = timezone.now()

        # Base queryset - main tasks only
        base_query = Task.objects.filter(parent__isnull=True)
        if project_id:
            base_query = base_query.filter(project_id=project_id)

        all_tasks = base_query

        # Status counts (non-zero only)
        status_counts = {}
        for status, label in TaskStatusChoices.choices:
            if status == TaskStatusChoices.ARCHIVED:
                continue
            count = all_tasks.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        # Key metrics
        active = all_tasks.filter(
            status__in=[
                TaskStatusChoices.PENDING,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.PAUSED,
            ]
        ).count()

        needs_attention = all_tasks.filter(
            status__in=[
                TaskStatusChoices.AWAITING_APPROVAL,
                TaskStatusChoices.BLOCKED,
                TaskStatusChoices.REVISIONS_REQUIRED,
            ]
        ).count()

        overdue = all_tasks.filter(
            due_at__lt=now,
            status__in=[
                TaskStatusChoices.PENDING,
                TaskStatusChoices.IN_PROGRESS,
                TaskStatusChoices.PAUSED,
            ],
        ).count()

        unassigned = all_tasks.filter(
            assignee__isnull=True,
            status__in=[TaskStatusChoices.PENDING, TaskStatusChoices.AWAITING_APPROVAL],
        ).count()

        result = {
            "total": all_tasks.count(),
            "active": active,
            "by_status": status_counts,
            "needs_attention": needs_attention,
            "overdue": overdue,
            "unassigned": unassigned,
        }

        if project_id:
            try:
                project = Project.objects.get(id=project_id)
                result["project"] = {"name": project.name, "code": project.code}
            except Project.DoesNotExist:
                pass

        return result


class GetMyTasksInput(BaseModel):
    """Input schema for GetMyTasksTool."""

    status_filter: Optional[str] = Field(default=None, description="Filter by status")
    limit: int = Field(default=10, description="Maximum results (default 10)")


class GetPendingTasksTool(BaseTool):
    """
    Get tasks that need attention (pending, blocked, needs review).
    Use this when user asks about tasks that need action.
    """

    name: str = "get_pending_tasks"
    description: str = """
    Get summary of tasks needing attention - pending, awaiting approval, blocked.
    Returns: Count by status and a sample list (max 10 tasks).
    """
    args_schema: Type[BaseModel] = GetMyTasksInput

    def _run(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return self._get_pending_sync(status_filter, min(limit, 15))

    async def _arun(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_pending_sync)(
            status_filter, min(limit, 15)
        )

    def _get_pending_sync(
        self, status_filter: Optional[str] = None, limit: int = 10
    ) -> Dict[str, Any]:
        """Get pending tasks - concise summary."""
        attention_statuses = [
            TaskStatusChoices.AWAITING_APPROVAL,
            TaskStatusChoices.PENDING,
            TaskStatusChoices.BLOCKED,
            TaskStatusChoices.REVISIONS_REQUIRED,
        ]

        base_query = Task.objects.filter(
            parent__isnull=True, status__in=attention_statuses
        )

        # Get counts by status
        status_counts = {}
        for status in attention_statuses:
            count = base_query.filter(status=status).count()
            if count > 0:
                status_counts[status] = count

        queryset = base_query.select_related("project", "assignee")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        total = queryset.count()

        tasks = []
        for task in queryset.order_by("priority", "created_at")[:limit]:
            tasks.append(
                {
                    "id": task.id,
                    "name": task.name[:50],
                    "status": task.status,
                    "priority": task.priority,
                    "project_code": task.project.code if task.project else None,
                    "assignee": task.assignee.name if task.assignee else "Unassigned",
                }
            )

        return {
            "total_needing_attention": total,
            "by_status": status_counts,
            "sample_tasks": tasks,
            "showing": len(tasks),
        }


class GetOverdueTasksInput(BaseModel):
    """Input schema for GetOverdueTasksTool."""

    limit: int = Field(default=10, description="Maximum results (default 10)")


class GetOverdueTasksTool(BaseTool):
    """
    Get overdue tasks (past due date and not completed).
    Use this when user asks about overdue or late tasks.
    """

    name: str = "get_overdue_tasks"
    description: str = """
    Get summary of overdue tasks (past due date, not completed).
    Returns: Total count and a sample list (max 10 tasks).
    """
    args_schema: Type[BaseModel] = GetOverdueTasksInput

    def _run(self, limit: int = 10) -> Dict[str, Any]:
        return self._get_overdue_sync(min(limit, 15))

    async def _arun(self, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._get_overdue_sync)(min(limit, 15))

    def _get_overdue_sync(self, limit: int = 10) -> Dict[str, Any]:
        """Get overdue tasks - concise summary."""
        now = timezone.now()

        active_statuses = [
            TaskStatusChoices.PENDING,
            TaskStatusChoices.IN_PROGRESS,
            TaskStatusChoices.PAUSED,
            TaskStatusChoices.BLOCKED,
            TaskStatusChoices.SUBMITTED,
            TaskStatusChoices.REVIEW,
        ]

        queryset = Task.objects.filter(
            parent__isnull=True, due_at__lt=now, status__in=active_statuses
        )

        total_overdue = queryset.count()

        tasks = []
        for task in queryset.select_related("project", "assignee").order_by("due_at")[
            :limit
        ]:
            days_overdue = (now - task.due_at).days if task.due_at else 0
            tasks.append(
                {
                    "id": task.id,
                    "name": task.name[:50],
                    "status": task.status,
                    "days_overdue": days_overdue,
                    "project_code": task.project.code if task.project else None,
                    "assignee": task.assignee.name if task.assignee else "Unassigned",
                }
            )

        return {
            "total_overdue": total_overdue,
            "sample_tasks": tasks,
            "showing": len(tasks),
        }


# =============================================================================
# DELETE TASK
# =============================================================================


class DeleteTaskInput(BaseModel):
    """Input schema for DeleteTaskTool."""

    task_id: int = Field(description="ID of the task to delete")
    reason: str = Field(
        default="",
        description="Reason for deletion (optional, for audit trail)",
    )


class DeleteTaskTool(BaseTool):
    """
    Delete an existing task.
    Use this when a task is no longer needed or was created in error.
    Note: This permanently deletes the task and all its data.
    """

    name: str = "delete_task"
    description: str = """
    Delete an existing task permanently.
    Use this when a task is no longer needed, was created in error, or is a duplicate.
    Note: This permanently deletes the task and all associated data (comments, time entries, etc.).
    Returns: Confirmation of deletion with task details.
    """
    args_schema: Type[BaseModel] = DeleteTaskInput

    def _run(self, task_id: int, reason: str = "") -> Dict[str, Any]:
        """For manual synchronous calls"""
        return self._delete_task_sync(task_id, reason)

    async def _arun(self, task_id: int, reason: str = "") -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._delete_task_sync)(task_id, reason)

    def _delete_task_sync(self, task_id: int, reason: str = "") -> Dict[str, Any]:
        """Execute the delete operation."""
        try:
            task = Task.objects.get(id=task_id)
            task_name = task.name
            project_code = task.project.code if task.project else None

            # Store deletion info in metadata before deleting
            deletion_info = {
                "deleted_task_id": task_id,
                "task_name": task_name,
                "project_code": project_code,
                "reason": reason,
                "deleted_at": timezone.now().isoformat(),
            }

            task.delete()

            logger.info(
                "[DeleteTaskTool] Deleted task %d: %s (project: %s)",
                task_id,
                task_name,
                project_code,
            )

            return {
                "success": True,
                "message": f"Task '{task_name}' (ID: {task_id}) has been deleted.",
                "deleted_task": deletion_info,
            }

        except Task.DoesNotExist:
            return {
                "success": False,
                "error": f"Task with ID {task_id} not found.",
            }
        except Exception as e:
            logger.error("[DeleteTaskTool] Error deleting task %d: %s", task_id, e)
            return {
                "success": False,
                "error": f"Failed to delete task: {str(e)}",
            }
