"""
LangChain tools for Project model operations.
"""

from typing import Any, Dict, List, Optional, Type
from asgiref.sync import sync_to_async
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from project.models import Project, Task
from project.constants import ProjectStatusChoices
from user.models import User
from user.constants import UserRoleChoices
from ai_agents.utils import clean_html
from ai_agents.tools._scope import (
    client_must,
    client_owns,
    scope_queryset_for_user,
)


class GetActiveProjectsInput(BaseModel):
    """Input schema for GetActiveProjectsTool."""

    status_filter: Optional[str] = Field(
        default=None,
        description="Filter projects by status. Options: pending, owner_approved, in_progress, review, revision, approved, completed, cancelled",
    )
    limit: int = Field(default=50, description="Maximum number of projects to return")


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

    def _run(self, status_filter: Optional[str] = None, limit: int = 50):
        """For manual synchronous calls"""
        return self._fetch_projects_sync(status_filter, limit)

    async def _arun(self, status_filter: Optional[str] = None, limit: int = 50):
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._fetch_projects_sync)(status_filter, limit)

    def _fetch_projects_sync(
        self, status_filter: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Execute the tool."""
        queryset = Project.objects.all().select_related("client", "work_type")
        queryset = scope_queryset_for_user(queryset, client_path="client")

        if status_filter:
            queryset = queryset.filter(status=status_filter)

        # Get projects with task count
        projects = []
        for project in queryset[:limit]:
            # Clean HTML from description
            description_clean = clean_html(project.description)
            description_preview = description_clean[:200] if description_clean else ""

            projects.append(
                {
                    "id": project.id,
                    "name": project.name,
                    "work_type": project.work_type.name if project.work_type else None,
                    "status": project.status,
                    "client_name": project.client.name if project.client else "Unknown",
                    "client_id": project.client.id if project.client else None,
                    "description": description_preview,
                    "priority": project.priority,
                    "complexity": project.complexity,
                    "start_date": str(project.start_date)
                    if project.start_date
                    else None,
                    "est_end_date": str(project.est_end_date)
                    if project.est_end_date
                    else None,
                    "task_count": project.tasks.count(),
                    "sub_requests_count": project.revisions.count(),
                    "hourly_rate": str(project.hourly_rate),
                    "billing_type": project.billing_type or None,
                    "billing_amount": str(project.billing_amount)
                    if project.billing_amount is not None
                    else None,
                    "created_at": str(project.created_at),
                }
            )

        return projects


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
        """For manual synchronous calls"""
        return self._fetch_project_details(project_id)

    async def _arun(self, project_id: int) -> Dict[str, Any]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._fetch_project_details)(project_id)

    def _fetch_project_details(self, project_id: int) -> Dict[str, Any]:
        """Execute the tool."""
        try:
            project = (
                Project.objects.select_related(
                    "client",
                    "work_type",
                    "delivery_method",
                )
                .prefetch_related(
                    "revisions",
                    "assets",
                    "merch_items__merch_item",
                    "merch_items__decoration_method",
                    "assignees",
                )
                .get(id=project_id)
            )
            denied = client_owns(project, client_path="client")
            if denied:
                return {"error": f"Project with ID {project_id} not found"}

            # Clean HTML from description and brief
            description_clean = clean_html(project.description)
            brief_clean = clean_html(project.brief)

            # Get sub-requests (child projects)
            sub_requests = []
            for sub_req in project.revisions.all():
                sub_requests.append(
                    {
                        "id": sub_req.id,
                        "name": sub_req.name,
                        "status": sub_req.status,
                        "description": clean_html(sub_req.description)[:200],
                        "priority": sub_req.priority,
                        "created_at": str(sub_req.created_at),
                    }
                )

            # Get assets (using GenericRelation)
            assets = []
            for asset in project.assets.filter(is_active=True):
                # Get filename from the file field
                file_name = asset.file.name.split("/")[-1] if asset.file else "Unnamed"
                assets.append(
                    {
                        "id": asset.id,
                        "file_name": file_name,
                        "file_type": asset.file_type,
                        "asset_type": asset.asset_type,
                        "url": asset.file.url if asset.file else None,
                        "tags": asset.tags if asset.tags else [],
                        "details": asset.details,
                    }
                )

            # Get merchandise items (from ProjectMerchItem relationship)
            merch_items = []
            for project_merch in project.merch_items.all():
                merch_items.append(
                    {
                        "merch_item_name": project_merch.merch_item.name
                        if project_merch.merch_item
                        else None,
                        "merch_item_id": project_merch.merch_item_id,
                        "brand": project_merch.brand,
                        "sizes": project_merch.sizes,  # This is a TextField containing size info
                        "decoration_method": project_merch.decoration_method.name
                        if project_merch.decoration_method
                        else None,
                        "decoration_method_id": project_merch.decoration_method_id,
                    }
                )

            # Calculate total quantity from merch_items sizes (Option B)
            def _calculate_quantity_from_sizes(merch_items_list):
                """
                Extract total quantity from sizes field.
                Sizes can be in formats like:
                - "S, M, L, XL" (no quantities)
                - "S: 10, M: 20, L: 15" (with quantities)
                - "Small (10), Medium (20)" (parentheses format)
                """
                total_qty = 0
                import re

                for item in merch_items_list:
                    sizes_text = item.get("sizes", "")
                    if not sizes_text:
                        continue

                    # Try to find patterns like "Size: Number" or "Size (Number)"
                    # Pattern 1: "S: 10" or "Small: 20"
                    qty_matches = re.findall(r":\s*(\d+)", sizes_text)
                    if qty_matches:
                        total_qty += sum(int(q) for q in qty_matches)
                        continue

                    # Pattern 2: "S (10)" or "Small (20)"
                    qty_matches = re.findall(r"\((\d+)\)", sizes_text)
                    if qty_matches:
                        total_qty += sum(int(q) for q in qty_matches)

                return total_qty if total_qty > 0 else None

            calculated_quantity = _calculate_quantity_from_sizes(merch_items)

            # Flatten first merch_item data for template compatibility
            first_merch = merch_items[0] if merch_items else {}

            # Build full shipping address
            ship_address_parts = []
            if project.ship_to_address:
                ship_address_parts.append(project.ship_to_address)
            if project.ship_to_city:
                ship_address_parts.append(project.ship_to_city)
            if project.ship_to_state:
                ship_address_parts.append(project.ship_to_state)
            if project.ship_to_zip:
                ship_address_parts.append(project.ship_to_zip)
            full_ship_address = (
                ", ".join(ship_address_parts) if ship_address_parts else ""
            )

            # Get proposal (NEW!)
            proposal_data = None
            if hasattr(project, "proposal"):
                proposal_data = {
                    "status": project.proposal.status,
                    "est_price": str(project.proposal.est_price),
                    "est_delivery_date": str(project.proposal.est_delivery_date)
                    if project.proposal.est_delivery_date
                    else None,
                    "num_allowed_task_revisions": project.proposal.num_allowed_task_revisions,
                    "url": project.proposal.url if project.proposal.url else None,
                }

            # Build focus context update
            ctx_update = {
                "project": {
                    "id": project.id,
                    "name": project.name,
                    "code": project.code,
                    "status": project.status,
                    "client_id": project.client_id,
                },
            }
            if project.client:
                ctx_update["client"] = {
                    "id": project.client.id,
                    "name": project.client.name,
                    "code": project.client.code,
                }

            return {
                "id": project.id,
                "name": project.name,
                "code": project.code,
                "status": project.status,
                "description": description_clean,
                "brief": brief_clean,
                "client": {
                    "id": project.client.id,
                    "name": project.client.name,
                    "email": project.client.email,
                }
                if project.client
                else None,
                "priority": project.priority,
                "complexity": project.complexity or "",
                "work_type": project.work_type.name if project.work_type else None,
                "work_type_category": project.work_type.category
                if project.work_type
                else None,
                "work_type_id": project.work_type_id,
                "delivery_method": project.delivery_method.name
                if project.delivery_method
                else None,
                "delivery_method_id": project.delivery_method_id,
                "start_date": str(project.start_date) if project.start_date else None,
                "est_end_date": str(project.est_end_date)
                if project.est_end_date
                else None,
                "desired_due_date": str(project.desired_due_date)
                if project.desired_due_date
                else None,
                # MERCHANDISE-SPECIFIC FIELDS (ARRAY)
                "merch_items": merch_items,
                "ship_to_name": project.ship_to_name,
                "ship_to_address": project.ship_to_address,
                "ship_to_city": project.ship_to_city,
                "ship_to_state": project.ship_to_state,
                "ship_to_zip": project.ship_to_zip,
                "full_ship_address": full_ship_address,
                # FLATTENED MERCH FIELDS (for template compatibility - uses first item)
                "merch_item": first_merch.get("merch_item_name"),
                "brand": first_merch.get("brand"),
                "decoration_method": first_merch.get("decoration_method"),
                "sizes": first_merch.get("sizes"),
                "sizes_breakdown": first_merch.get("sizes"),  # alias for template
                "quantity": calculated_quantity,
                # REVISION CONTROL (NEW!)
                "num_allowed_task_revisions": project.num_allowed_task_revisions,
                "count_used_task_revisions": project.count_used_task_revisions,
                # BILLING CONFIG
                "hourly_rate": str(project.hourly_rate),
                "billing_type": project.billing_type or None,
                "billing_amount": str(project.billing_amount)
                if project.billing_amount is not None
                else None,
                "billing_cycle_day": project.billing_cycle_day,
                "last_billing_date": str(project.last_billing_date)
                if project.last_billing_date
                else None,
                "next_billing_date": str(project.next_billing_date)
                if project.next_billing_date
                else None,
                # ASSIGNEES
                "assignees": [
                    {"id": u.id, "name": u.name, "email": u.email, "role": u.role}
                    for u in project.assignees.all()
                ],
                # ASSETS (NEW!)
                "assets": assets,
                # PROPOSAL (NEW!)
                "proposal": proposal_data,
                # HIERARCHY
                "sub_requests": sub_requests,
                "sub_requests_count": len(sub_requests),
                "task_count": project.tasks.count(),
                # Focus context
                "_context_update": ctx_update,
            }
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}


class UpdateProjectStatusInput(BaseModel):
    """Input schema for UpdateProjectStatusTool."""

    project_id: int = Field(description="ID of the project to update")
    new_status: str = Field(
        description="New status to set. Options: pending, owner_approved, in_progress, on_hold, review, revision, approved, completed, cancelled, archived"
    )
    reason: Optional[str] = Field(
        default=None,
        description="Optional reason or comment for the status change",
    )


class UpdateProjectStatusTool(BaseTool):
    """
    Tool to update a project's status.
    Use this when the user wants to change a project's status (e.g., approve, start, complete, cancel).
    Validates status prerequisites before updating.
    """

    name: str = "update_project_status"
    description: str = """
    Update a project's status. Validates that the status transition is allowed.
    Valid statuses: pending, owner_approved, in_progress, on_hold, review, revision, approved, completed, cancelled, archived.
    Returns: Updated project info or error with details on why the transition is not allowed.
    """
    args_schema: Type[BaseModel] = UpdateProjectStatusInput

    def _run(
        self, project_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        return self._update_status_sync(project_id, new_status, reason)

    async def _arun(
        self, project_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(self._update_status_sync)(
            project_id, new_status, reason
        )

    def _update_status_sync(
        self, project_id: int, new_status: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """Execute the status update."""
        # CLIENTs cannot move their own project through staff stages — that's
        # LFB's internal workflow. Approvals that genuinely need the client's
        # sign-off flow through HITL approval forms, not this tool.
        denied = client_must()
        if denied:
            return {"error": denied}

        # Forward stages require no blocking badges — same gate the DRF
        # serializer enforces. Mirrored here so agents calling the tool
        # directly get the SAME rejection instead of looping on retries.
        _FORWARD_STAGES = {
            ProjectStatusChoices.IN_PROGRESS,
            ProjectStatusChoices.REVIEW,
            ProjectStatusChoices.APPROVED,
            ProjectStatusChoices.COMPLETED,
            ProjectStatusChoices.BILLABLE,
            ProjectStatusChoices.BILLED,
        }

        # Validate the new_status value
        valid_statuses = [choice[0] for choice in ProjectStatusChoices.choices]
        if new_status not in valid_statuses:
            return {
                "error": f"Invalid status '{new_status}'. Valid statuses: {', '.join(valid_statuses)}"
            }

        try:
            project = Project.objects.select_related("client").get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project with ID {project_id} not found"}

        old_status = project.status

        if old_status == new_status:
            return {
                "success": True,
                "already_in_status": True,
                "message": (
                    f"Project '{project.name}' is already in '{new_status}' "
                    f"status. No change made. Do NOT retry this call."
                ),
                "id": project.id,
                "name": project.name,
                "status": project.status,
            }

        # Blocking-badge gate for forward stages. Explicit so agents
        # trying to transition a project that has an unresolved blocking
        # badge get a clear next-step instead of silently failing.
        if new_status in _FORWARD_STAGES:
            from ai_agents.services.badge_rules import BadgeRulesEngine
            engine = BadgeRulesEngine()
            blocking = engine.get_blocking_badges(project)
            if blocking:
                return {
                    "error": (
                        f"Cannot advance project '{project.name}' to "
                        f"'{new_status}' — {len(blocking)} blocking badge(s) "
                        f"must be resolved first. Do NOT retry update_project_status. "
                        f"Instead, call apply_badge_option on each blocking badge "
                        f"(use get_badge_options to see valid option keys)."
                    ),
                    "blocked_by_badges": True,
                    "blocking_badge_ids": [b.id for b in blocking],
                    "blocking_badge_descriptions": [
                        {"id": b.id, "rule_key": b.rule_key, "description": b.description}
                        for b in blocking
                    ],
                    "next_action": "apply_badge_option",
                }

        # Validate status prerequisites
        status_prerequisites = {
            ProjectStatusChoices.IN_PROGRESS: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.ON_HOLD: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
            ],
            ProjectStatusChoices.REVIEW: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
            ],
            ProjectStatusChoices.REVISION: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.APPROVED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
            ],
            ProjectStatusChoices.COMPLETED: [
                ProjectStatusChoices.APPROVED_BY_OWNER,
                ProjectStatusChoices.IN_PROGRESS,
                ProjectStatusChoices.REVIEW,
                ProjectStatusChoices.APPROVED,
            ],
        }

        if new_status in status_prerequisites:
            missing = []
            for prereq_status in status_prerequisites[new_status]:
                if not getattr(project, f"{prereq_status}_at", None):
                    missing.append(prereq_status)
            if missing:
                return {
                    "error": f"Cannot set status to '{new_status}'. "
                    f"The project must first pass through: {', '.join(missing)}. "
                    f"Current status: '{old_status}'.",
                    "current_status": old_status,
                    "required_statuses": missing,
                }

        # Update the status
        project.status = new_status
        project.save(update_fields=["status"])

        return {
            "success": True,
            "message": f"Project '{project.name}' status updated from '{old_status}' to '{new_status}'.",
            "id": project.id,
            "name": project.name,
            "code": project.code,
            "old_status": old_status,
            "new_status": new_status,
            "client": project.client.name if project.client else None,
        }


class GetProjectTasksInput(BaseModel):
    """Input schema for GetProjectTasksTool."""

    project_id: int = Field(description="ID of the project")
    status_filter: Optional[str] = Field(
        default=None,
        description="Filter tasks by status: awaiting_approval, pending, in_progress, paused, completed, cancelled",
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

    def _run(
        self, project_id: int, status_filter: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """For manual synchronous calls"""
        return self._fetch_project_tasks_sync(project_id, status_filter)

    async def _arun(
        self, project_id: int, status_filter: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """For async calls (agent / async API view)"""
        return await sync_to_async(self._fetch_project_tasks_sync)(
            project_id, status_filter
        )

    def _fetch_project_tasks_sync(
        self, project_id: int, status_filter: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Execute the tool."""
        try:
            queryset = Task.objects.filter(
                project_id=project_id,
                parent__isnull=True,  # Only get parent tasks, not subtasks
            ).select_related("assignee", "assigned_by")
            # CLIENT users: the task's project must belong to them, else empty.
            queryset = scope_queryset_for_user(queryset, client_path="project__client")

            if status_filter:
                queryset = queryset.filter(status=status_filter)

            tasks = []
            for task in queryset:
                # Clean HTML from description
                description_clean = clean_html(task.description)

                tasks.append(
                    {
                        "id": task.id,
                        "name": task.name,
                        "description": description_clean,
                        "status": task.status,
                        "priority": task.priority,
                        # 'assignee': {
                        #     'id': task.assignee.id,
                        #     'name': task.assignee.name,
                        #     'email': task.assignee.email,
                        # } if task.assignee else None,
                        # 'assigned_by': {
                        #     'id': task.assigned_by.id,
                        #     'name': task.assigned_by.name,
                        # } if task.assigned_by else None,
                        # 'due_at': str(task.due_at) if task.due_at else None,
                        # 'started_at': str(task.started_at) if task.started_at else None,
                        # 'completed_at': str(task.completed_at) if task.completed_at else None,
                        # 'total_tracked_hours': round(task.total_tracked_hours, 2),
                        # 'is_active': task.is_active,
                        # 'is_ai_generated': task.is_ai_generated,
                        # 'subtask_count': task.subtasks.count(),
                        # 'created_at': str(task.created_at),
                        # 'updated_at': str(task.updated_at),
                    }
                )

            return tasks
        except Exception as e:
            return [{"error": str(e)}]


# =============================================================================
# PROJECT CREATION TOOLS
# =============================================================================


class CreateProjectInput(BaseModel):
    """Input schema for CreateProjectTool."""

    name: str = Field(description="Project name")
    description: str = Field(description="Project description with order details")
    client_id: int = Field(description="ID of the client this project is for")
    priority: Optional[int] = Field(
        default=2, description="Project priority: 1=Urgent, 2=High, 3=Medium, 4=Low"
    )
    complexity: Optional[str] = Field(
        default="medium", description="Project complexity: simple, medium, complex"
    )
    start_date: Optional[str] = Field(
        default=None, description="Project start date (YYYY-MM-DD)"
    )
    est_end_date: Optional[str] = Field(
        default=None, description="Estimated end date (YYYY-MM-DD)"
    )


class CreateProjectTool(BaseTool):
    """
    Create a new project for a client.
    Use this when processing order intake and a project needs to be created.
    """

    name: str = "create_project"
    description: str = """
    Create a new project for a client.
    Use this during order intake when a new project is needed for the order.
    Projects are the containers for orders and tasks.

    Returns: The created project details including ID for use in order creation.
    """
    args_schema: Type[BaseModel] = CreateProjectInput

    def _run(
        self,
        name: str,
        description: str,
        client_id: int,
        priority: str = "medium",
        complexity: str = "standard",
        start_date: Optional[str] = None,
        est_end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._create_project_sync(
            name, description, client_id, priority, complexity, start_date, est_end_date
        )

    async def _arun(
        self,
        name: str,
        description: str,
        client_id: int,
        priority: str = "medium",
        complexity: str = "standard",
        start_date: Optional[str] = None,
        est_end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._create_project_sync)(
            name, description, client_id, priority, complexity, start_date, est_end_date
        )

    def _create_project_sync(
        self,
        name: str,
        description: str,
        client_id: int,
        priority: str = "medium",
        complexity: str = "standard",
        start_date: Optional[str] = None,
        est_end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new project."""
        from django.db import transaction
        from datetime import datetime

        # Direct project creation is internal-staff-only. CLIENT users create
        # projects through the `project_intake` agent (ProjectCreationService).
        denied = client_must()
        if denied:
            return {"success": False, "error": denied}

        try:
            with transaction.atomic():
                # Get client
                client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)

                # Create project
                project = Project.objects.create(
                    name=name,
                    description=description,
                    client=client,
                    priority=priority,
                    complexity=complexity,
                    status=ProjectStatusChoices.PENDING,
                )

                # Set dates if provided
                if start_date:
                    try:
                        project.start_date = datetime.fromisoformat(start_date).date()
                    except:
                        pass

                if est_end_date:
                    try:
                        project.est_end_date = datetime.fromisoformat(
                            est_end_date
                        ).date()
                    except:
                        pass

                project.save()

                return {
                    "success": True,
                    "project_id": project.id,
                    "project_name": project.name,
                    "client_name": client.name,
                    "status": project.status,
                    "message": f"Project '{project.name}' created successfully for {client.name}",
                }

        except User.DoesNotExist:
            return {
                "success": False,
                "error": f"Client with ID {client_id} not found",
                "message": "Failed to create project - invalid client",
            }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "message": "Failed to create project",
            }


class BrowseLFBPortfolioInput(BaseModel):
    work_type: Optional[str] = Field(
        default=None,
        description="Optional filter by work type name (e.g. 'Logo Design', 'Apparel', 'Print Design')",
    )
    limit: int = Field(default=20, description="Maximum number of projects to return")


class BrowseLFBPortfolioTool(BaseTool):
    """
    Returns a shallow public-safe portfolio of LFB projects for client browsing.
    Exposes only: project name, work type, status, and a brief description excerpt.
    No client names, financial data, or task details are included.
    Available to all users including CLIENT role.
    """

    name: str = "browse_lfb_portfolio"
    description: str = (
        "Browse a high-level list of LFB projects to understand the types of work LFB does. "
        "Returns project name, work type, status, and a short description. "
        "Use when a client asks 'what kind of work does LFB do?' or wants to see examples "
        "of other project types. Does NOT show client names or financial details."
    )
    args_schema: Type[BaseModel] = BrowseLFBPortfolioInput

    def _run(self, work_type: Optional[str] = None, limit: int = 20):
        return self._fetch_portfolio(work_type, limit)

    async def _arun(self, work_type: Optional[str] = None, limit: int = 20):
        return await sync_to_async(self._fetch_portfolio)(work_type, limit)

    def _fetch_portfolio(self, work_type: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        qs = Project.objects.select_related("work_type").filter(is_active=True)
        if work_type:
            qs = qs.filter(work_type__name__icontains=work_type)
        projects = []
        for project in qs.order_by("-created_at")[:limit]:
            description_clean = clean_html(project.description)
            projects.append(
                {
                    "name": project.name,
                    "work_type": project.work_type.name if project.work_type else None,
                    "status": project.status,
                    "description_preview": description_clean[:150] if description_clean else "",
                }
            )
        return projects
