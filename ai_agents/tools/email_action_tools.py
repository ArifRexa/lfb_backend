"""
Email Action Tools for AI Agents.

Tools that take action based on email content — creating tasks, projects,
or suggesting responses. These tools prepare data and delegate to
existing agents/tools for the actual creation.

Provides tools for:
- Creating tasks from email action items
- Creating projects from email requests
- Suggesting email responses
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# CREATE TASK FROM EMAIL
# =============================================================================


class CreateTaskFromEmailInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to create task from")
    task_name: str = Field(description="Name for the task")
    description: Optional[str] = Field(default=None, description="Task description (auto-generated from email if not provided)")
    project_id: Optional[int] = Field(default=None, description="Project to link the task to (uses email's project if not provided)")
    assignee_id: Optional[int] = Field(default=None, description="User ID to assign the task to")
    priority: int = Field(default=3, description="Priority 1-5 (1=highest)")
    due_date: Optional[str] = Field(default=None, description="Due date (YYYY-MM-DD)")


class CreateTaskFromEmailTool(BaseTool):
    """Create a task based on email content. Write operation."""

    name: str = "create_task_from_email"
    description: str = """
    Create a task linked to a specific email. Automatically:
    - Extracts context from the email for the task description
    - Links the task to the email's project (if set)
    - References the email in the task description for traceability
    Write operation — requires confirmation.
    """
    args_schema: Type[BaseModel] = CreateTaskFromEmailInput

    def _run(self, email_id: int, task_name: str, description: Optional[str] = None,
             project_id: Optional[int] = None, assignee_id: Optional[int] = None,
             priority: int = 3, due_date: Optional[str] = None) -> Dict[str, Any]:
        return self._create_sync(email_id, task_name, description, project_id, assignee_id, priority, due_date)

    async def _arun(self, email_id: int, task_name: str, description: Optional[str] = None,
                    project_id: Optional[int] = None, assignee_id: Optional[int] = None,
                    priority: int = 3, due_date: Optional[str] = None) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(
            email_id, task_name, description, project_id, assignee_id, priority, due_date
        )

    def _create_sync(self, email_id: int, task_name: str, description: Optional[str],
                     project_id: Optional[int], assignee_id: Optional[int],
                     priority: int, due_date: Optional[str]) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail
        from project.models import Task

        try:
            email = GmailEmail.objects.select_related("client", "project").get(id=email_id)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email {email_id} not found"}

        # Resolve project
        resolved_project_id = project_id or (email.project_id if email.project else None)
        if not resolved_project_id:
            return {
                "error": "No project linked to this email. Please provide a project_id.",
                "email_client": email.client.name if email.client else None,
            }

        # Build description from email if not provided
        if not description:
            preview = email.get_body_preview(500)
            description = (
                f"Task created from email by {email.sender_name or email.sender_email}\n"
                f"Subject: {email.subject}\n"
                f"Received: {email.received_at}\n\n"
                f"Email content:\n{preview}"
            )

        try:
            task = Task(
                name=task_name,
                description=description,
                project_id=resolved_project_id,
                assignee_id=assignee_id,
                priority=priority,
            )
            if due_date:
                from datetime import datetime
                task.due_date = datetime.strptime(due_date, "%Y-%m-%d").date()

            task.save()

            return {
                "success": True,
                "task_id": task.id,
                "task_name": task.name,
                "project_id": resolved_project_id,
                "email_subject": email.subject,
                "message": f'Task "{task_name}" created from email "{email.subject}"',
            }

        except Exception as e:
            return {"error": f"Failed to create task: {str(e)}"}


# =============================================================================
# CREATE PROJECT FROM EMAIL
# =============================================================================


class CreateProjectFromEmailInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to create project from")
    project_name: Optional[str] = Field(default=None, description="Project name (auto-generated from email subject if not provided)")
    work_type_id: Optional[int] = Field(default=None, description="WorkType ID")


class CreateProjectFromEmailTool(BaseTool):
    """Create a project request based on email content. Write operation."""

    name: str = "create_project_from_email"
    description: str = """
    Create a new project request based on an email. Automatically:
    - Uses the email subject as the project name (if not provided)
    - Links the project to the email's client (if set)
    - Links the email to the new project
    - Adds email content as the project description
    Write operation — requires confirmation.
    """
    args_schema: Type[BaseModel] = CreateProjectFromEmailInput

    def _run(self, email_id: int, project_name: Optional[str] = None,
             work_type_id: Optional[int] = None) -> Dict[str, Any]:
        return self._create_sync(email_id, project_name, work_type_id)

    async def _arun(self, email_id: int, project_name: Optional[str] = None,
                    work_type_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(email_id, project_name, work_type_id)

    def _create_sync(self, email_id: int, project_name: Optional[str],
                     work_type_id: Optional[int]) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail
        from project.models import Project

        try:
            email = GmailEmail.objects.select_related("client", "project").get(id=email_id)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email {email_id} not found"}

        if email.project:
            return {
                "error": f"Email is already linked to project: {email.project.name} (ID: {email.project_id})",
            }

        name = project_name or email.subject or f"Project from email {email_id}"
        preview = email.get_body_preview(1000)
        description = (
            f"Project created from email by {email.sender_name or email.sender_email}\n"
            f"Subject: {email.subject}\n"
            f"Received: {email.received_at}\n\n"
            f"{preview}"
        )

        try:
            project = Project(
                name=name,
                description=description,
                client_id=email.client_id,
                work_type_id=work_type_id,
            )
            project.save()

            # Link email to project
            email.project = project
            email.save(update_fields=["project"])

            return {
                "success": True,
                "project_id": project.id,
                "project_code": project.code,
                "project_name": project.name,
                "client": email.client.name if email.client else None,
                "email_subject": email.subject,
                "message": f'Project "{project.name}" ({project.code}) created from email "{email.subject}"',
            }

        except Exception as e:
            return {"error": f"Failed to create project: {str(e)}"}


# =============================================================================
# SUGGEST EMAIL RESPONSE
# =============================================================================


class SuggestEmailResponseInput(BaseModel):
    email_id: int = Field(description="GmailEmail ID to suggest a response for")
    tone: str = Field(default="professional", description="Response tone: professional, friendly, formal")


class SuggestEmailResponseTool(BaseTool):
    """Suggest a response to an email based on its content. Read-only."""

    name: str = "suggest_email_response"
    description: str = """
    Analyze an email and suggest a response. Returns the email context
    and a structured suggestion the user can review and use.
    Read-only — does not send any email.
    """
    args_schema: Type[BaseModel] = SuggestEmailResponseInput

    def _run(self, email_id: int, tone: str = "professional") -> Dict[str, Any]:
        return self._suggest_sync(email_id, tone)

    async def _arun(self, email_id: int, tone: str = "professional") -> Dict[str, Any]:
        return await sync_to_async(self._suggest_sync)(email_id, tone)

    def _suggest_sync(self, email_id: int, tone: str) -> Dict[str, Any]:
        from integration.models.gmail import GmailEmail

        try:
            email = GmailEmail.objects.select_related("client", "project").get(id=email_id)
        except GmailEmail.DoesNotExist:
            return {"error": f"Email {email_id} not found"}

        # Provide context for the LLM to generate a response
        # The actual response generation is done by the LLM agent, not this tool
        return {
            "email_id": email.id,
            "sender": email.sender_email,
            "sender_name": email.sender_name,
            "subject": email.subject,
            "body_preview": email.get_body_preview(500),
            "client": email.client.name if email.client else None,
            "project": email.project.name if email.project else None,
            "received_at": str(email.received_at),
            "tone": tone,
            "instruction": (
                "Use this email context to draft a response. The LLM should compose "
                "the response based on the email content, client relationship, and "
                f"requested tone ({tone}). Do NOT actually send the email."
            ),
        }
