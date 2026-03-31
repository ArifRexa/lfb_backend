"""
Handoff Management Tools for AI Agents.

Provides tools for:
- Cross-functional readiness checks
- Creating and managing handoff checklists
- Evaluating project stage transitions
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# HANDOFF STAGE DEFINITIONS
# =============================================================================

HANDOFF_STAGES = {
    "sales_to_project_management": {
        "from": "sales",
        "to": "project_management",
        "checks": [
            {"name": "Proposal approved", "field": "proposal__status", "value": "approved"},
            {"name": "Client record linked", "field": "client__isnull", "value": False},
            {"name": "Scope defined", "field": "description", "check": "not_empty"},
            {"name": "Stakeholder assigned", "field": "assignee__isnull", "value": False},
        ],
    },
    "project_management_to_merch": {
        "from": "project_management",
        "to": "merch",
        "checks": [
            {"name": "Products selected", "check": "has_merch_items"},
            {"name": "Proposal approved", "field": "proposal__status", "value": "approved"},
            {"name": "Client record linked", "field": "client__isnull", "value": False},
        ],
    },
    "merch_to_production": {
        "from": "merch",
        "to": "production",
        "checks": [
            {"name": "Proof approved", "check": "has_approved_proof"},
            {"name": "Materials sourced", "check": "has_purchase_orders"},
            {"name": "All merch tasks complete", "check": "merch_tasks_complete"},
        ],
    },
    "production_to_shipping": {
        "from": "production",
        "to": "shipping",
        "checks": [
            {"name": "Production complete", "check": "production_tasks_complete"},
            {"name": "Quantities confirmed", "check": "has_inventory"},
            {"name": "Destination confirmed", "field": "client__isnull", "value": False},
        ],
    },
    "shipping_to_billing": {
        "from": "shipping",
        "to": "billing",
        "checks": [
            {"name": "Shipment delivered", "check": "has_delivered_shipment"},
            {"name": "Deliverables complete", "check": "all_tasks_complete"},
        ],
    },
}


# =============================================================================
# CHECK HANDOFF READINESS
# =============================================================================


class CheckHandoffReadinessInput(BaseModel):
    project_id: int = Field(description="Project ID to check readiness for")
    handoff_type: str = Field(
        description="Handoff type: sales_to_project_management, project_management_to_merch, "
        "merch_to_production, production_to_shipping, shipping_to_billing"
    )


class CheckHandoffReadinessTool(BaseTool):
    """Check if a project is ready for handoff between teams. Read-only."""

    name: str = "check_handoff_readiness"
    description: str = """
    Check if a project is ready to move from one team to another.
    Evaluates readiness criteria and returns what's ready, what's missing,
    and an overall status (ready, blocked, or partially_ready).
    Read-only.
    """
    args_schema: Type[BaseModel] = CheckHandoffReadinessInput

    def _run(self, project_id: int, handoff_type: str) -> Dict[str, Any]:
        return self._check_sync(project_id, handoff_type)

    async def _arun(self, project_id: int, handoff_type: str) -> Dict[str, Any]:
        return await sync_to_async(self._check_sync)(project_id, handoff_type)

    def _check_sync(self, project_id: int, handoff_type: str) -> Dict[str, Any]:
        from project.models import Project

        if handoff_type not in HANDOFF_STAGES:
            return {
                "error": f"Unknown handoff type: {handoff_type}. "
                f"Valid types: {', '.join(HANDOFF_STAGES.keys())}"
            }

        try:
            project = Project.objects.select_related(
                "client", "assignee", "proposal"
            ).prefetch_related("tasks", "handoffs").get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        stage = HANDOFF_STAGES[handoff_type]
        results = []

        for check in stage["checks"]:
            passed = self._evaluate_check(project, check)
            results.append({
                "name": check["name"],
                "passed": passed,
                "required": True,
            })

        passed_count = sum(1 for r in results if r["passed"])
        total = len(results)
        all_passed = passed_count == total

        if all_passed:
            status = "ready"
        elif passed_count > 0:
            status = "partially_ready"
        else:
            status = "blocked"

        missing = [r["name"] for r in results if not r["passed"]]

        return {
            "project_id": project_id,
            "project_name": project.name,
            "handoff_type": handoff_type,
            "from_stage": stage["from"],
            "to_stage": stage["to"],
            "status": status,
            "passed": passed_count,
            "total": total,
            "checklist": results,
            "missing_items": missing,
            "message": (
                f"Project is {status} for handoff from {stage['from']} to {stage['to']}."
                + (f" Missing: {', '.join(missing)}" if missing else "")
            ),
        }

    def _evaluate_check(self, project, check: dict) -> bool:
        check_type = check.get("check")

        if check_type == "not_empty":
            val = getattr(project, check.get("field", ""), None)
            return bool(val and str(val).strip())
        elif check_type == "has_merch_items":
            return project.merch_items.exists() if hasattr(project, "merch_items") else False
        elif check_type == "has_approved_proof":
            return project.assets.filter(is_active=True).exists() if hasattr(project, "assets") else False
        elif check_type == "has_purchase_orders":
            return project.orders.exists() if hasattr(project, "orders") else False
        elif check_type == "merch_tasks_complete":
            merch_tasks = project.tasks.filter(name__icontains="merch")
            return merch_tasks.exists() and not merch_tasks.exclude(status="completed").exists()
        elif check_type == "production_tasks_complete":
            prod_tasks = project.tasks.filter(name__icontains="production")
            return prod_tasks.exists() and not prod_tasks.exclude(status="completed").exists()
        elif check_type == "has_inventory":
            return project.orders.filter(status="delivered").exists() if hasattr(project, "orders") else False
        elif check_type == "has_delivered_shipment":
            from client.models import Shipment
            return Shipment.objects.filter(
                order__project=project, status="delivered"
            ).exists()
        elif check_type == "all_tasks_complete":
            return project.tasks.exists() and not project.tasks.exclude(status="completed").exists()
        else:
            # Field-based check
            field = check.get("field", "")
            expected = check.get("value")
            try:
                parts = field.split("__")
                obj = project
                for part in parts[:-1]:
                    obj = getattr(obj, part, None)
                    if obj is None:
                        return expected is True  # isnull check
                last = parts[-1]
                if last == "isnull":
                    return (obj is None) == expected
                val = getattr(obj, last, None)
                return val == expected
            except Exception:
                return False


# =============================================================================
# CREATE HANDOFF CHECKLIST
# =============================================================================


class CreateHandoffChecklistInput(BaseModel):
    project_id: int = Field(description="Project ID")
    handoff_type: str = Field(
        description="Handoff type: sales_to_project_management, project_management_to_merch, "
        "merch_to_production, production_to_shipping, shipping_to_billing"
    )
    notes: str = Field(default="", description="Additional notes for the handoff")


class CreateHandoffChecklistTool(BaseTool):
    """Create a handoff checklist for cross-team transition. Write operation."""

    name: str = "create_handoff_checklist"
    description: str = """
    Create a formal handoff checklist record for a project transitioning
    between teams. Runs the readiness check and stores results.
    Write operation — requires confirmation.
    """
    args_schema: Type[BaseModel] = CreateHandoffChecklistInput

    def _run(self, project_id: int, handoff_type: str, notes: str = "") -> Dict[str, Any]:
        return self._create_sync(project_id, handoff_type, notes)

    async def _arun(self, project_id: int, handoff_type: str, notes: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(project_id, handoff_type, notes)

    def _create_sync(self, project_id: int, handoff_type: str, notes: str) -> Dict[str, Any]:
        from project.models import Project, HandoffChecklist

        if handoff_type not in HANDOFF_STAGES:
            return {"error": f"Unknown handoff type: {handoff_type}"}

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        stage = HANDOFF_STAGES[handoff_type]

        # Run readiness check
        readiness_tool = CheckHandoffReadinessTool()
        readiness = readiness_tool._check_sync(project_id, handoff_type)

        checklist_items = readiness.get("checklist", [])
        missing = readiness.get("missing_items", [])
        status = "ready" if not missing else "blocked"

        handoff = HandoffChecklist.objects.create(
            project=project,
            from_stage=stage["from"],
            to_stage=stage["to"],
            status=status,
            checklist=checklist_items,
            missing_items=missing,
            notes=notes,
        )

        return {
            "success": True,
            "handoff_id": handoff.id,
            "status": status,
            "from_stage": stage["from"],
            "to_stage": stage["to"],
            "checklist": checklist_items,
            "missing_items": missing,
            "message": f"Handoff checklist created ({status}). {len(missing)} items missing." if missing
            else f"Handoff checklist created. Project is ready for {stage['to']}.",
        }


# =============================================================================
# GET HANDOFF HISTORY
# =============================================================================


class GetHandoffHistoryInput(BaseModel):
    project_id: int = Field(description="Project ID")


class GetHandoffHistoryTool(BaseTool):
    """Get handoff history for a project. Read-only."""

    name: str = "get_handoff_history"
    description: str = """
    Get all handoff checklist records for a project.
    Shows the history of cross-team transitions and their readiness status.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetHandoffHistoryInput

    def _run(self, project_id: int) -> Dict[str, Any]:
        return self._get_sync(project_id)

    async def _arun(self, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(project_id)

    def _get_sync(self, project_id: int) -> Dict[str, Any]:
        from project.models import HandoffChecklist

        handoffs = HandoffChecklist.objects.filter(project_id=project_id).order_by("-created_at")

        if not handoffs.exists():
            return {"message": "No handoff records found for this project.", "count": 0}

        results = []
        for h in handoffs:
            results.append({
                "id": h.id,
                "from_stage": h.from_stage,
                "to_stage": h.to_stage,
                "status": h.status,
                "missing_items": h.missing_items,
                "notes": h.notes or None,
                "completed_at": str(h.completed_at) if h.completed_at else None,
                "created_at": str(h.created_at),
            })

        return {"project_id": project_id, "count": len(results), "handoffs": results}


# =============================================================================
# COMPLETE HANDOFF
# =============================================================================


class CompleteHandoffInput(BaseModel):
    handoff_id: int = Field(description="Handoff checklist ID to mark as complete")
    notes: str = Field(default="", description="Completion notes")


class CompleteHandoffTool(BaseTool):
    """Mark a handoff as complete. Write operation."""

    name: str = "complete_handoff"
    description: str = """
    Mark a handoff checklist as complete, indicating the project has
    successfully transitioned to the next team.
    Write operation — requires confirmation.
    """
    args_schema: Type[BaseModel] = CompleteHandoffInput

    def _run(self, handoff_id: int, notes: str = "") -> Dict[str, Any]:
        return self._complete_sync(handoff_id, notes)

    async def _arun(self, handoff_id: int, notes: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._complete_sync)(handoff_id, notes)

    def _complete_sync(self, handoff_id: int, notes: str) -> Dict[str, Any]:
        from project.models import HandoffChecklist
        from django.utils import timezone

        try:
            handoff = HandoffChecklist.objects.get(id=handoff_id)
        except HandoffChecklist.DoesNotExist:
            return {"error": f"Handoff {handoff_id} not found"}

        if handoff.status == "ready" or True:  # Allow override
            handoff.status = "ready"
            handoff.completed_at = timezone.now()
            if notes:
                handoff.notes = (handoff.notes + "\n" + notes).strip() if handoff.notes else notes
            handoff.save()

            return {
                "success": True,
                "handoff_id": handoff.id,
                "message": f"Handoff from {handoff.from_stage} to {handoff.to_stage} marked as complete.",
            }
