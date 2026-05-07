"""
Extension tools for project/task AI agent coverage.

Fills gaps around:
- Project billing config (hourly_rate, billing_type, billing_amount, billing_cycle_day)
- Project assignees management (M2M add/remove)
- Project proposal creation
- Project merch item add
- Task production_stage query & update
- Task linking to PurchaseOrder / Shipment / Bill
- Task section and is_billable updates

Writes are registered for HITL approval via ai_agents/hitl/config.py.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from django.db import transaction
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool

from project.models import Project, Task, ProjectProposal, ProjectMerchItem, MerchItem, DecorationMethod
from project.models.task import Section
from project.constants import (
    ProductionStageChoices,
    ProjectProposalStatusChoices,
)
from client.constants import ClientBillingTypeChoices
from user.models import User
from ai_agents.tools._scope import client_must


def _deny_if_client() -> Optional[Dict[str, Any]]:
    """Short-circuit helper for every write tool in this module.

    Every tool here is an internal-staff write (billing config, assignees,
    production stage, task-FK linking, etc.). CLIENTs must never trigger
    these directly — their workflow goes through HITL approval forms the
    operations team sees, not direct tool calls.
    """
    denied = client_must()
    if denied:
        return {"error": denied, "success": False}
    return None


# ---------------------------------------------------------------------------
# Project: hourly_rate
# ---------------------------------------------------------------------------


class UpdateProjectHourlyRateInput(BaseModel):
    project_id: int = Field(description="ID of the project to update")
    hourly_rate: float = Field(
        description="New hourly rate (USD) for out-of-scope/timer-based work"
    )


class UpdateProjectHourlyRateTool(BaseTool):
    name: str = "update_project_hourly_rate"
    description: str = (
        "Set the hourly_rate on a project. Used for timer-billable/out-of-scope work. "
        "Requires human approval."
    )
    args_schema: Type[BaseModel] = UpdateProjectHourlyRateInput

    def _run(self, project_id: int, hourly_rate: float) -> Dict[str, Any]:
        return self._sync(project_id, hourly_rate)

    async def _arun(self, project_id: int, hourly_rate: float) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(project_id, hourly_rate)

    def _sync(self, project_id: int, hourly_rate: float) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}
        try:
            rate = Decimal(str(hourly_rate))
        except (InvalidOperation, TypeError):
            return {"error": f"Invalid hourly_rate: {hourly_rate}"}
        if rate < 0:
            return {"error": "hourly_rate cannot be negative"}

        old = project.hourly_rate
        project.hourly_rate = rate
        project.save(update_fields=["hourly_rate"])
        return {
            "success": True,
            "project_id": project.id,
            "project_name": project.name,
            "old_hourly_rate": str(old),
            "new_hourly_rate": str(rate),
        }


# ---------------------------------------------------------------------------
# Project: assignees
# ---------------------------------------------------------------------------


class ProjectAssigneeInput(BaseModel):
    project_id: int = Field(description="ID of the project")
    user_id: int = Field(description="ID of the user to add/remove")


class AddProjectAssigneeTool(BaseTool):
    name: str = "add_project_assignee"
    description: str = (
        "Add a user to the project's assignee list (M2M). Requires approval."
    )
    args_schema: Type[BaseModel] = ProjectAssigneeInput

    def _run(self, project_id: int, user_id: int) -> Dict[str, Any]:
        return self._sync(project_id, user_id)

    async def _arun(self, project_id: int, user_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(project_id, user_id)

    def _sync(self, project_id: int, user_id: int) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}
        try:
            user = User.objects.get(id=user_id, is_active=True)
        except User.DoesNotExist:
            return {"error": f"Active user {user_id} not found"}

        if project.assignees.filter(id=user.id).exists():
            return {
                "success": True,
                "already_assigned": True,
                "project_id": project.id,
                "user_id": user.id,
                "user_name": user.name,
            }
        project.assignees.add(user)
        return {
            "success": True,
            "project_id": project.id,
            "project_name": project.name,
            "user_id": user.id,
            "user_name": user.name,
            "message": f"Added {user.name} to project '{project.name}'",
        }


class RemoveProjectAssigneeTool(BaseTool):
    name: str = "remove_project_assignee"
    description: str = (
        "Remove a user from the project's assignee list (M2M). Requires approval."
    )
    args_schema: Type[BaseModel] = ProjectAssigneeInput

    def _run(self, project_id: int, user_id: int) -> Dict[str, Any]:
        return self._sync(project_id, user_id)

    async def _arun(self, project_id: int, user_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(project_id, user_id)

    def _sync(self, project_id: int, user_id: int) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}
        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return {"error": f"User {user_id} not found"}

        if not project.assignees.filter(id=user.id).exists():
            return {
                "success": True,
                "not_assigned": True,
                "project_id": project.id,
                "user_id": user.id,
            }
        project.assignees.remove(user)
        return {
            "success": True,
            "project_id": project.id,
            "project_name": project.name,
            "user_id": user.id,
            "user_name": user.name,
            "message": f"Removed {user.name} from project '{project.name}'",
        }


# ---------------------------------------------------------------------------
# Project: billing config
# ---------------------------------------------------------------------------


class UpdateProjectBillingConfigInput(BaseModel):
    project_id: int = Field(description="ID of the project")
    billing_type: Optional[str] = Field(
        default=None,
        description="Billing type (see ClientBillingTypeChoices). Leave blank to keep current.",
    )
    billing_amount: Optional[float] = Field(
        default=None, description="Flat billing amount (USD)"
    )
    billing_cycle_day: Optional[int] = Field(
        default=None,
        description="Day of month the invoice is generated (1-28)",
    )


class UpdateProjectBillingConfigTool(BaseTool):
    name: str = "update_project_billing_config"
    description: str = (
        "Update project-level billing configuration: billing_type, billing_amount, billing_cycle_day. "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateProjectBillingConfigInput

    def _run(
        self,
        project_id: int,
        billing_type: Optional[str] = None,
        billing_amount: Optional[float] = None,
        billing_cycle_day: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._sync(project_id, billing_type, billing_amount, billing_cycle_day)

    async def _arun(
        self,
        project_id: int,
        billing_type: Optional[str] = None,
        billing_amount: Optional[float] = None,
        billing_cycle_day: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(
            project_id, billing_type, billing_amount, billing_cycle_day
        )

    def _sync(
        self,
        project_id: int,
        billing_type: Optional[str],
        billing_amount: Optional[float],
        billing_cycle_day: Optional[int],
    ) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        update_fields: List[str] = []

        if billing_type is not None:
            valid = [c[0] for c in ClientBillingTypeChoices.choices]
            if billing_type not in valid:
                return {
                    "error": f"Invalid billing_type '{billing_type}'. Valid: {', '.join(valid)}"
                }
            project.billing_type = billing_type
            update_fields.append("billing_type")

        if billing_amount is not None:
            try:
                project.billing_amount = Decimal(str(billing_amount))
            except (InvalidOperation, TypeError):
                return {"error": f"Invalid billing_amount: {billing_amount}"}
            update_fields.append("billing_amount")

        if billing_cycle_day is not None:
            if not (1 <= int(billing_cycle_day) <= 28):
                return {"error": "billing_cycle_day must be between 1 and 28"}
            project.billing_cycle_day = int(billing_cycle_day)
            update_fields.append("billing_cycle_day")

        if not update_fields:
            return {"error": "No fields provided to update"}

        project.save(update_fields=update_fields)
        return {
            "success": True,
            "project_id": project.id,
            "project_name": project.name,
            "updated_fields": update_fields,
            "billing_type": project.billing_type,
            "billing_amount": str(project.billing_amount)
            if project.billing_amount is not None
            else None,
            "billing_cycle_day": project.billing_cycle_day,
        }


# ---------------------------------------------------------------------------
# Project: proposal
# ---------------------------------------------------------------------------


class CreateProjectProposalInput(BaseModel):
    project_id: int = Field(description="ID of the project")
    est_price: float = Field(description="Estimated price (USD)")
    url: str = Field(description="Proposal document URL")
    est_delivery_date: Optional[str] = Field(
        default=None, description="Estimated delivery date (YYYY-MM-DD)"
    )
    num_allowed_task_revisions: int = Field(
        default=3, description="Number of revisions allowed"
    )


class CreateProjectProposalTool(BaseTool):
    name: str = "create_project_proposal"
    description: str = (
        "Create a ProjectProposal for a project (est_price, delivery date, revision count, url). "
        "Requires approval. One proposal per project."
    )
    args_schema: Type[BaseModel] = CreateProjectProposalInput

    def _run(
        self,
        project_id: int,
        est_price: float,
        url: str,
        est_delivery_date: Optional[str] = None,
        num_allowed_task_revisions: int = 3,
    ) -> Dict[str, Any]:
        return self._sync(
            project_id, est_price, url, est_delivery_date, num_allowed_task_revisions
        )

    async def _arun(
        self,
        project_id: int,
        est_price: float,
        url: str,
        est_delivery_date: Optional[str] = None,
        num_allowed_task_revisions: int = 3,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(
            project_id, est_price, url, est_delivery_date, num_allowed_task_revisions
        )

    def _sync(
        self,
        project_id: int,
        est_price: float,
        url: str,
        est_delivery_date: Optional[str],
        num_allowed_task_revisions: int,
    ) -> Dict[str, Any]:
        from datetime import datetime

        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        if hasattr(project, "proposal"):
            return {
                "error": f"Project {project_id} already has a proposal (id={project.proposal.id})",
                "existing_proposal_id": project.proposal.id,
            }

        delivery_date = None
        if est_delivery_date:
            try:
                delivery_date = datetime.fromisoformat(est_delivery_date).date()
            except ValueError:
                return {"error": f"Invalid est_delivery_date: {est_delivery_date}"}

        try:
            price = Decimal(str(est_price))
        except (InvalidOperation, TypeError):
            return {"error": f"Invalid est_price: {est_price}"}

        with transaction.atomic():
            proposal = ProjectProposal.objects.create(
                project=project,
                est_price=price,
                est_delivery_date=delivery_date,
                num_allowed_task_revisions=num_allowed_task_revisions,
                url=url,
                status=ProjectProposalStatusChoices.PENDING,
            )

        return {
            "success": True,
            "proposal_id": proposal.id,
            "project_id": project.id,
            "est_price": str(proposal.est_price),
            "est_delivery_date": str(proposal.est_delivery_date)
            if proposal.est_delivery_date
            else None,
            "num_allowed_task_revisions": proposal.num_allowed_task_revisions,
            "status": proposal.status,
        }


# ---------------------------------------------------------------------------
# Project: merch item
# ---------------------------------------------------------------------------


class AddProjectMerchItemInput(BaseModel):
    project_id: int = Field(description="ID of the project")
    merch_item_id: int = Field(description="ID of the MerchItem catalog entry")
    brand: Optional[str] = Field(default="", description="Brand name")
    sizes: Optional[str] = Field(
        default="", description="Sizes breakdown (free-form, e.g. 'S: 10, M: 20')"
    )
    decoration_method_id: Optional[int] = Field(
        default=None, description="ID of DecorationMethod"
    )


class AddProjectMerchItemTool(BaseTool):
    name: str = "add_project_merch_item"
    description: str = (
        "Add a merchandise item (ProjectMerchItem) to a project with brand, sizes, decoration method. "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = AddProjectMerchItemInput

    def _run(
        self,
        project_id: int,
        merch_item_id: int,
        brand: str = "",
        sizes: str = "",
        decoration_method_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._sync(
            project_id, merch_item_id, brand, sizes, decoration_method_id
        )

    async def _arun(
        self,
        project_id: int,
        merch_item_id: int,
        brand: str = "",
        sizes: str = "",
        decoration_method_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(
            project_id, merch_item_id, brand, sizes, decoration_method_id
        )

    def _sync(
        self,
        project_id: int,
        merch_item_id: int,
        brand: str,
        sizes: str,
        decoration_method_id: Optional[int],
    ) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}
        try:
            merch_item = MerchItem.objects.get(id=merch_item_id)
        except MerchItem.DoesNotExist:
            return {"error": f"MerchItem {merch_item_id} not found"}

        decoration = None
        if decoration_method_id is not None:
            try:
                decoration = DecorationMethod.objects.get(id=decoration_method_id)
            except DecorationMethod.DoesNotExist:
                return {
                    "error": f"DecorationMethod {decoration_method_id} not found"
                }

        pmi = ProjectMerchItem.objects.create(
            project=project,
            merch_item=merch_item,
            brand=brand or "",
            sizes=sizes or "",
            decoration_method=decoration,
        )
        return {
            "success": True,
            "project_merch_item_id": pmi.id,
            "project_id": project.id,
            "merch_item_name": merch_item.name,
            "brand": pmi.brand,
            "sizes": pmi.sizes,
            "decoration_method": decoration.name if decoration else None,
        }


# ---------------------------------------------------------------------------
# Task: production_stage
# ---------------------------------------------------------------------------


class UpdateTaskProductionStageInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    production_stage: str = Field(
        description=(
            "New production stage. One of: "
            "not_started, out_for_vendor_quote, in_design, awaiting_client_review, "
            "in_production, complete_in_hands, ready_to_bill, billed"
        )
    )


class UpdateTaskProductionStageTool(BaseTool):
    name: str = "update_task_production_stage"
    description: str = (
        "Advance a production task's production_stage (separate from status). "
        "Only meaningful on tasks linked to a purchase order. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskProductionStageInput

    def _run(self, task_id: int, production_stage: str) -> Dict[str, Any]:
        return self._sync(task_id, production_stage)

    async def _arun(self, task_id: int, production_stage: str) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(task_id, production_stage)

    def _sync(self, task_id: int, production_stage: str) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        valid = [c[0] for c in ProductionStageChoices.choices]
        if production_stage not in valid:
            return {
                "error": f"Invalid production_stage '{production_stage}'. Valid: {', '.join(valid)}"
            }
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found"}

        old = task.production_stage
        task.production_stage = production_stage
        task.save(update_fields=["production_stage", "production_stage_updated_at"])
        return {
            "success": True,
            "task_id": task.id,
            "task_name": task.name,
            "old_production_stage": old,
            "new_production_stage": production_stage,
            "production_stage_updated_at": str(task.production_stage_updated_at)
            if task.production_stage_updated_at
            else None,
        }


class GetProductionStageByPurchaseOrderInput(BaseModel):
    purchase_order_id: int = Field(description="ID of the purchase order")


class GetProductionStageByPurchaseOrderTool(BaseTool):
    name: str = "get_production_stage_by_purchase_order"
    description: str = (
        "List production_stage for all tasks linked to a purchase order. Read-only."
    )
    args_schema: Type[BaseModel] = GetProductionStageByPurchaseOrderInput

    def _run(self, purchase_order_id: int) -> Dict[str, Any]:
        return self._sync(purchase_order_id)

    async def _arun(self, purchase_order_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(purchase_order_id)

    def _sync(self, purchase_order_id: int) -> Dict[str, Any]:
        tasks = Task.objects.filter(purchase_order_id=purchase_order_id).values(
            "id",
            "name",
            "status",
            "production_stage",
            "production_stage_updated_at",
        )
        return {
            "purchase_order_id": purchase_order_id,
            "count": len(tasks),
            "tasks": [
                {
                    "id": t["id"],
                    "name": t["name"],
                    "status": t["status"],
                    "production_stage": t["production_stage"],
                    "production_stage_updated_at": str(t["production_stage_updated_at"])
                    if t["production_stage_updated_at"]
                    else None,
                }
                for t in tasks
            ],
        }


# ---------------------------------------------------------------------------
# Task: link to PO / Shipment / Billing
# ---------------------------------------------------------------------------


def _update_task_fk(task_id: int, field: str, related_id: Optional[int]) -> Dict[str, Any]:
    """Generic helper: set (or unset) a FK on Task by field name."""
    from django.apps import apps as django_apps

    if (denied := _deny_if_client()):
        return denied
    try:
        task = Task.objects.get(id=task_id)
    except Task.DoesNotExist:
        return {"error": f"Task {task_id} not found"}

    if related_id is None:
        setattr(task, field, None)
        task.save(update_fields=[field])
        return {
            "success": True,
            "task_id": task.id,
            "field": field,
            "new_value": None,
            "message": f"Cleared {field} on task {task.id}",
        }

    fk = Task._meta.get_field(field)
    related_model = fk.related_model
    try:
        related_obj = related_model.objects.get(id=related_id)
    except related_model.DoesNotExist:
        return {
            "error": f"{related_model.__name__} with id {related_id} not found"
        }

    setattr(task, field, related_obj)
    task.save(update_fields=[field])
    return {
        "success": True,
        "task_id": task.id,
        "field": field,
        "new_value": related_id,
        "message": f"Linked task {task.id} to {related_model.__name__} {related_id}",
    }


class UpdateTaskPurchaseOrderInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    purchase_order_id: Optional[int] = Field(
        default=None,
        description="ID of the PurchaseOrder to link, or null to unlink",
    )


class UpdateTaskPurchaseOrderTool(BaseTool):
    name: str = "update_task_purchase_order"
    description: str = (
        "Link (or unlink, by passing null) a task to a PurchaseOrder. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskPurchaseOrderInput

    def _run(self, task_id: int, purchase_order_id: Optional[int] = None) -> Dict[str, Any]:
        return _update_task_fk(task_id, "purchase_order", purchase_order_id)

    async def _arun(
        self, task_id: int, purchase_order_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(_update_task_fk)(
            task_id, "purchase_order", purchase_order_id
        )


class UpdateTaskShipmentInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    shipment_id: Optional[int] = Field(
        default=None, description="ID of the Shipment to link, or null to unlink"
    )


class UpdateTaskShipmentTool(BaseTool):
    name: str = "update_task_shipment"
    description: str = (
        "Link (or unlink) a task to a Shipment. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskShipmentInput

    def _run(self, task_id: int, shipment_id: Optional[int] = None) -> Dict[str, Any]:
        return _update_task_fk(task_id, "shipment", shipment_id)

    async def _arun(
        self, task_id: int, shipment_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(_update_task_fk)(task_id, "shipment", shipment_id)


class UpdateTaskBillingInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    billing_id: Optional[int] = Field(
        default=None, description="ID of the Bill to link, or null to unlink"
    )


class UpdateTaskBillingTool(BaseTool):
    name: str = "update_task_billing"
    description: str = (
        "Link (or unlink) a task to a Bill. Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskBillingInput

    def _run(self, task_id: int, billing_id: Optional[int] = None) -> Dict[str, Any]:
        return _update_task_fk(task_id, "billing", billing_id)

    async def _arun(
        self, task_id: int, billing_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(_update_task_fk)(task_id, "billing", billing_id)


# ---------------------------------------------------------------------------
# Task: section, is_billable
# ---------------------------------------------------------------------------


class UpdateTaskSectionInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    section_id: Optional[int] = Field(
        default=None, description="ID of the Section to move the task to, or null to clear"
    )


class UpdateTaskSectionTool(BaseTool):
    name: str = "update_task_section"
    description: str = (
        "Move a task to a Section (or clear its section). Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskSectionInput

    def _run(self, task_id: int, section_id: Optional[int] = None) -> Dict[str, Any]:
        return self._sync(task_id, section_id)

    async def _arun(
        self, task_id: int, section_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(task_id, section_id)

    def _sync(self, task_id: int, section_id: Optional[int]) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found"}
        if section_id is None:
            task.section = None
            task.save(update_fields=["section"])
            return {"success": True, "task_id": task.id, "section_id": None}
        try:
            section = Section.objects.get(id=section_id)
        except Section.DoesNotExist:
            return {"error": f"Section {section_id} not found"}
        # Ensure section belongs to same project (if scoped)
        if section.project_id and task.project_id and section.project_id != task.project_id:
            return {
                "error": "Section belongs to a different project than the task"
            }
        task.section = section
        task.save(update_fields=["section"])
        return {
            "success": True,
            "task_id": task.id,
            "section_id": section.id,
            "section_name": section.name,
        }


class UpdateTaskIsBillableInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    is_billable: bool = Field(description="Mark the task as billable or not")


class UpdateTaskIsTimerBillableInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    is_timer_billable: bool = Field(description="Mark the task timer as billable or not")


class UpdateTaskIsBillableTool(BaseTool):
    name: str = "update_task_is_billable"
    description: str = (
        "Set is_billable flag on a task (ready-for-billing flag). Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskIsBillableInput

    def _run(self, task_id: int, is_billable: bool) -> Dict[str, Any]:
        return self._sync(task_id, is_billable)

    async def _arun(self, task_id: int, is_billable: bool) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(task_id, is_billable)

    def _sync(self, task_id: int, is_billable: bool) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found"}
        old = task.is_billable
        task.is_billable = bool(is_billable)
        task.save(update_fields=["is_billable"])
        return {
            "success": True,
            "task_id": task.id,
            "task_name": task.name,
            "old_is_billable": old,
            "new_is_billable": task.is_billable,
        }


class UpdateTaskIsTimerBillableTool(BaseTool):
    name: str = "update_task_is_timer_billable"
    description: str = (
        "Set is_timer_billable flag on a task (timer billing flag). Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskIsTimerBillableInput

    def _run(self, task_id: int, is_timer_billable: bool) -> Dict[str, Any]:
        return self._sync(task_id, is_timer_billable)

    async def _arun(self, task_id: int, is_timer_billable: bool) -> Dict[str, Any]:
        return await sync_to_async(self._sync)(task_id, is_timer_billable)

    def _sync(self, task_id: int, is_timer_billable: bool) -> Dict[str, Any]:
        if (denied := _deny_if_client()):
            return denied
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return {"error": f"Task {task_id} not found"}
        old = task.is_timer_billable
        task.is_timer_billable = bool(is_timer_billable)
        task.save(update_fields=["is_timer_billable"])
        return {
            "success": True,
            "task_id": task.id,
            "task_name": task.name,
            "old_is_timer_billable": old,
            "new_is_timer_billable": task.is_timer_billable,
        }


class UpdateTaskCustomerOrderInput(BaseModel):
    task_id: int = Field(description="ID of the task")
    customer_order_id: Optional[int] = Field(
        default=None,
        description="ID of the customer order (CO) to link, or null to unlink",
    )


class UpdateTaskCustomerOrderTool(BaseTool):
    name: str = "update_task_customer_order"
    description: str = (
        "Link (or unlink, by passing null) a task to a Customer Order (CO / sale order). "
        "Use this when a task needs to be connected to its corresponding customer order. "
        "Requires approval."
    )
    args_schema: Type[BaseModel] = UpdateTaskCustomerOrderInput

    def _run(self, task_id: int, customer_order_id: Optional[int] = None) -> Dict[str, Any]:
        return _update_task_fk(task_id, "customer_order", customer_order_id)

    async def _arun(
        self, task_id: int, customer_order_id: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(_update_task_fk)(
            task_id, "customer_order", customer_order_id
        )
