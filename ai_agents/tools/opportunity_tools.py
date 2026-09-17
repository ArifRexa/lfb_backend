"""
Opportunity Management Tools for AI Agents.

Provides tools for:
- Creating and searching opportunities (pre-proposal intake)
- Qualifying opportunities for readiness
- Converting opportunities to proposals or projects
- Updating opportunity status and details
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# CREATE OPPORTUNITY
# =============================================================================


class CreateOpportunityInput(BaseModel):
    client_id: int = Field(description="ID of the client this opportunity belongs to")
    title: str = Field(description="Short title describing the opportunity")
    opportunity_type: str = Field(
        default="other",
        description="Type: merchandise (or merch), restock, production, design, print, branding, website, photography, other",
    )
    scope_summary: str = Field(default="", description="Brief description of what the client wants")
    estimated_budget: Optional[float] = Field(default=None, description="Estimated budget in USD")
    target_date: Optional[str] = Field(default=None, description="Target delivery date YYYY-MM-DD")
    urgency: str = Field(default="normal", description="Urgency: low, normal, high, urgent")
    source: str = Field(default="", description="How this came in: referral, email, website, etc.")
    is_net_new: bool = Field(default=True, description="True=new work, False=reorder/expansion")
    needs_proposal: bool = Field(default=True, description="True if formal proposal required")
    notes: str = Field(default="", description="Internal notes about this opportunity")


class CreateOpportunityTool(BaseTool):
    """
    Create a new opportunity (pre-proposal intake record).
    Use when a client expresses interest that hasn't become a formal project yet.
    Requires HITL approval before saving.
    """

    name: str = "create_opportunity"
    description: str = """
    Create a new opportunity (pre-proposal intake) for a client.
    Use when a client shows interest but no formal project or proposal exists yet.
    Returns the created opportunity with its code (OPP-XXX).
    """
    args_schema: Type[BaseModel] = CreateOpportunityInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        client_id: int,
        title: str,
        opportunity_type: str = "other",
        scope_summary: str = "",
        estimated_budget: Optional[float] = None,
        target_date: Optional[str] = None,
        urgency: str = "normal",
        source: str = "",
        is_net_new: bool = True,
        needs_proposal: bool = True,
        notes: str = "",
    ) -> Dict[str, Any]:
        from project.models import Opportunity
        from user.models import User
        from user.constants import UserRoleChoices

        try:
            client = User.objects.get(id=client_id, role=UserRoleChoices.CLIENT)
        except User.DoesNotExist:
            return {"error": f"Client with ID {client_id} not found"}

        opp = Opportunity(
            client=client,
            title=title,
            opportunity_type=opportunity_type,
            scope_summary=scope_summary,
            urgency=urgency,
            source=source,
            is_net_new=is_net_new,
            needs_proposal=needs_proposal,
            notes=notes,
        )
        if estimated_budget is not None:
            opp.estimated_budget = estimated_budget
        if target_date:
            from datetime import date as date_type
            try:
                opp.target_date = date_type.fromisoformat(target_date)
            except ValueError:
                pass
        opp.save()

        return {
            "success": True,
            "opportunity_id": opp.id,
            "code": opp.full_code,
            "title": opp.title,
            "status": opp.status,
            "client": {"id": client.id, "name": client.name},
            "assigned_pm": {"id": opp.assigned_pm_id, "name": opp.assigned_pm.name},
            "message": f"Opportunity {opp.full_code} created successfully.",
            "_context_update": {
                "opportunity": {"id": opp.id, "code": opp.full_code, "title": opp.title}
            },
        }


# =============================================================================
# SEARCH OPPORTUNITIES
# =============================================================================


class SearchOpportunitiesInput(BaseModel):
    query: str = Field(default="", description="Search by title, scope, source, or client name")
    status: Optional[str] = Field(default=None, description="Filter by status: new, qualified, proposal_requested, converted, lost, archived")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=10, description="Max results to return")


class SearchOpportunitiesTool(BaseTool):
    """
    Search for opportunities by title, scope, client, or status.
    Use to find existing intake records before creating a new one.
    """

    name: str = "search_opportunities"
    description: str = """
    Search for opportunities (pre-proposal intake records).
    Filter by title/scope text, status, or client.
    Returns list with key details.
    """
    args_schema: Type[BaseModel] = SearchOpportunitiesInput

    def _run(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, status, client_id, min(limit, 30))

    async def _arun(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, status, client_id, min(limit, 30))

    def _search_sync(self, query: str, status: Optional[str], client_id: Optional[int], limit: int) -> Dict[str, Any]:
        from project.models import Opportunity

        qs = Opportunity.objects.select_related("client", "assigned_pm")

        if query:
            qs = qs.filter(
                Q(title__icontains=query)
                | Q(scope_summary__icontains=query)
                | Q(source__icontains=query)
                | Q(client__name__icontains=query)
            )
        if status:
            qs = qs.filter(status=status)
        if client_id:
            qs = qs.filter(client_id=client_id)

        total = qs.count()
        results = []
        for opp in qs.order_by("-created_at")[:limit]:
            results.append({
                "id": opp.id,
                "code": opp.full_code,
                "title": opp.title,
                "status": opp.status,
                "urgency": opp.urgency,
                "opportunity_type": opp.opportunity_type,
                "client": opp.client.name,
                "assigned_pm": (
                    {"id": opp.assigned_pm_id, "name": opp.assigned_pm.name}
                    if opp.assigned_pm_id else None
                ),
                "target_date": str(opp.target_date) if opp.target_date else None,
                "created_at": str(opp.created_at.date()),
            })

        if not results:
            return {"message": "No opportunities found matching your criteria.", "count": 0}

        return {
            "total_matches": total,
            "showing": len(results),
            "opportunities": results,
        }


# =============================================================================
# GET OPPORTUNITY DETAILS
# =============================================================================


class GetOpportunityDetailsInput(BaseModel):
    opportunity_identifier: str = Field(description="Opportunity ID or code (e.g. OPP-001 or 1)")


class GetOpportunityDetailsTool(BaseTool):
    """
    Get full details of a specific opportunity including linked proposal/project.
    """

    name: str = "get_opportunity_details"
    description: str = """
    Get full details of an opportunity by ID or code (e.g. 'OPP-001').
    Returns all fields including linked proposal and project if set.
    """
    args_schema: Type[BaseModel] = GetOpportunityDetailsInput

    def _run(self, opportunity_identifier: str) -> Dict[str, Any]:
        return self._get_sync(opportunity_identifier)

    async def _arun(self, opportunity_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(opportunity_identifier)

    def _get_sync(self, opportunity_identifier: str) -> Dict[str, Any]:
        from project.models import Opportunity

        qs = Opportunity.objects.select_related("client", "assigned_pm")
        opp = None
        if opportunity_identifier.isdigit():
            opp = qs.filter(id=int(opportunity_identifier)).first()
        if not opp:
            # Try by code (numeric part)
            code_part = opportunity_identifier.upper().replace("OPP-", "").lstrip("0")
            if code_part.isdigit():
                opp = qs.filter(code=int(code_part)).first()
        if not opp:
            return {"error": f"Opportunity not found: {opportunity_identifier}"}

        result = {
            "id": opp.id,
            "code": opp.full_code,
            "title": opp.title,
            "status": opp.status,
            "urgency": opp.urgency,
            "opportunity_type": opp.opportunity_type,
            "vertical": opp.vertical or None,
            "scope_summary": opp.scope_summary or None,
            "estimated_budget": float(opp.estimated_budget) if opp.estimated_budget else None,
            "target_date": str(opp.target_date) if opp.target_date else None,
            "source": opp.source or None,
            "is_net_new": opp.is_net_new,
            "needs_proposal": opp.needs_proposal,
            "notes": opp.notes or None,
            "client": {"id": opp.client_id, "name": opp.client.name},
            "assigned_pm": (
                {"id": opp.assigned_pm_id, "name": opp.assigned_pm.name}
                if opp.assigned_pm_id else None
            ),
            "proposal_id": opp.proposal_id,
            "project_id": opp.project_id,
            "created_at": str(opp.created_at.date()),
        }

        result["_context_update"] = {
            "opportunity": {"id": opp.id, "code": opp.full_code, "title": opp.title}
        }
        return result


# =============================================================================
# QUALIFY OPPORTUNITY
# =============================================================================


class QualifyOpportunityInput(BaseModel):
    opportunity_id: int = Field(description="ID of the opportunity to qualify")


class QualifyOpportunityTool(BaseTool):
    """
    Assess whether an opportunity has enough information to proceed to a proposal.
    Checks client, scope, budget range, target date, and stakeholder presence.
    Read-only — does not modify the opportunity.
    """

    name: str = "qualify_opportunity"
    description: str = """
    Assess whether an opportunity is ready for proposal creation.
    Checks: client resolved, scope defined, timeline known, budget known/estimated.
    Returns: qualified / partially_qualified / blocked with a checklist.
    Does NOT modify the opportunity.
    """
    args_schema: Type[BaseModel] = QualifyOpportunityInput

    def _run(self, opportunity_id: int) -> Dict[str, Any]:
        return self._qualify_sync(opportunity_id)

    async def _arun(self, opportunity_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._qualify_sync)(opportunity_id)

    def _qualify_sync(self, opportunity_id: int) -> Dict[str, Any]:
        from project.models import Opportunity

        try:
            opp = Opportunity.objects.select_related("client").get(id=opportunity_id)
        except Opportunity.DoesNotExist:
            return {"error": f"Opportunity {opportunity_id} not found"}

        checks = {
            "client_exists": bool(opp.client_id),
            "scope_defined": bool(opp.scope_summary and len(opp.scope_summary) > 10),
            "deadline_known": bool(opp.target_date),
            "budget_known": bool(opp.estimated_budget),
            "urgency_set": opp.urgency != "normal",
            "stakeholder_identified": opp.stakeholders.exists(),
        }

        passed = sum(1 for v in checks.values() if v)
        total = len(checks)

        if passed == total:
            qualification = "qualified"
        elif passed >= total // 2:
            qualification = "partially_qualified"
        else:
            qualification = "blocked"

        missing = [k.replace("_", " ") for k, v in checks.items() if not v]

        return {
            "opportunity_id": opportunity_id,
            "code": opp.full_code,
            "title": opp.title,
            "qualification": qualification,
            "score": f"{passed}/{total}",
            "checks": checks,
            "missing": missing,
            "recommendation": (
                "Ready for proposal creation."
                if qualification == "qualified"
                else f"Still needed: {', '.join(missing)}"
            ),
        }


# =============================================================================
# UPDATE OPPORTUNITY
# =============================================================================


class UpdateOpportunityInput(BaseModel):
    opportunity_id: int = Field(description="ID of the opportunity to update")
    status: Optional[str] = Field(default=None, description="New status: new, qualified, proposal_requested, converted, lost, archived")
    title: Optional[str] = Field(default=None, description="Updated title")
    scope_summary: Optional[str] = Field(default=None, description="Updated scope summary")
    estimated_budget: Optional[float] = Field(default=None, description="Updated estimated budget")
    target_date: Optional[str] = Field(default=None, description="Updated target date YYYY-MM-DD")
    urgency: Optional[str] = Field(default=None, description="Updated urgency: low, normal, high, urgent")
    notes: Optional[str] = Field(default=None, description="Updated notes")


class UpdateOpportunityTool(BaseTool):
    """
    Update an opportunity's status, scope, budget, timeline, or notes.
    Requires HITL approval before saving.
    """

    name: str = "update_opportunity"
    description: str = """
    Update an opportunity's fields: status, scope, budget, timeline, urgency, notes.
    Returns updated opportunity details.
    """
    args_schema: Type[BaseModel] = UpdateOpportunityInput

    def _run(self, opportunity_id: int, **kwargs) -> Dict[str, Any]:
        return self._update_sync(opportunity_id, **kwargs)

    async def _arun(self, opportunity_id: int, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._update_sync)(opportunity_id, **kwargs)

    def _update_sync(
        self,
        opportunity_id: int,
        status: Optional[str] = None,
        title: Optional[str] = None,
        scope_summary: Optional[str] = None,
        estimated_budget: Optional[float] = None,
        target_date: Optional[str] = None,
        urgency: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        from project.models import Opportunity

        try:
            opp = Opportunity.objects.get(id=opportunity_id)
        except Opportunity.DoesNotExist:
            return {"error": f"Opportunity {opportunity_id} not found"}

        updated = []
        if status:
            opp.status = status
            updated.append("status")
        if title:
            opp.title = title
            updated.append("title")
        if scope_summary:
            opp.scope_summary = scope_summary
            updated.append("scope_summary")
        if estimated_budget is not None:
            opp.estimated_budget = estimated_budget
            updated.append("estimated_budget")
        if target_date:
            from datetime import date as date_type
            try:
                opp.target_date = date_type.fromisoformat(target_date)
                updated.append("target_date")
            except ValueError:
                pass
        if urgency:
            opp.urgency = urgency
            updated.append("urgency")
        if notes is not None:
            opp.notes = notes
            updated.append("notes")

        if not updated:
            return {"success": False, "message": "No fields provided to update"}

        opp.save()
        return {
            "success": True,
            "opportunity_id": opp.id,
            "code": opp.full_code,
            "updated_fields": updated,
            "status": opp.status,
            "message": f"Opportunity {opp.full_code} updated: {', '.join(updated)}",
        }


# =============================================================================
# CONVERT OPPORTUNITY TO PROPOSAL
# =============================================================================


class ConvertToProposalInput(BaseModel):
    opportunity_id: int = Field(description="ID of the opportunity to convert")
    proposal_id: int = Field(description="ID of the existing ProjectProposal to link")


class ConvertToProposalTool(BaseTool):
    """
    Link an opportunity to an existing proposal, changing its status to proposal_requested.
    Requires HITL approval.
    """

    name: str = "convert_opportunity_to_proposal"
    description: str = """
    Convert an opportunity to proposal stage by linking it to an existing proposal.
    Updates opportunity status to 'proposal_requested'.
    Use after a proposal record already exists.
    """
    args_schema: Type[BaseModel] = ConvertToProposalInput

    def _run(self, opportunity_id: int, proposal_id: int) -> Dict[str, Any]:
        return self._convert_sync(opportunity_id, proposal_id)

    async def _arun(self, opportunity_id: int, proposal_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._convert_sync)(opportunity_id, proposal_id)

    def _convert_sync(self, opportunity_id: int, proposal_id: int) -> Dict[str, Any]:
        from project.models import Opportunity, ProjectProposal

        try:
            opp = Opportunity.objects.get(id=opportunity_id)
        except Opportunity.DoesNotExist:
            return {"error": f"Opportunity {opportunity_id} not found"}

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        opp.proposal = proposal
        opp.status = "proposal_requested"
        opp.save()

        return {
            "success": True,
            "opportunity_id": opp.id,
            "opportunity_code": opp.full_code,
            "proposal_id": proposal.id,
            "message": f"Opportunity {opp.full_code} linked to proposal and status updated to 'proposal_requested'.",
        }


# =============================================================================
# CONVERT OPPORTUNITY TO PROJECT (FAST-PATH)
# =============================================================================


class ConvertToProjectInput(BaseModel):
    opportunity_id: int = Field(description="ID of the opportunity to convert directly to a project")
    project_id: int = Field(description="ID of the existing Project to link")


class ConvertToProjectTool(BaseTool):
    """
    Link an opportunity directly to a project (fast-path, no proposal required).
    Updates opportunity status to 'converted'. Requires HITL approval.
    """

    name: str = "convert_opportunity_to_project"
    description: str = """
    Convert an opportunity directly to a project (bypassing formal proposal stage).
    Use for internal or fast-path work.
    Updates opportunity status to 'converted'.
    """
    args_schema: Type[BaseModel] = ConvertToProjectInput

    def _run(self, opportunity_id: int, project_id: int) -> Dict[str, Any]:
        return self._convert_sync(opportunity_id, project_id)

    async def _arun(self, opportunity_id: int, project_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._convert_sync)(opportunity_id, project_id)

    def _convert_sync(self, opportunity_id: int, project_id: int) -> Dict[str, Any]:
        from project.models import Opportunity, Project

        try:
            opp = Opportunity.objects.get(id=opportunity_id)
        except Opportunity.DoesNotExist:
            return {"error": f"Opportunity {opportunity_id} not found"}

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        opp.project = project
        opp.status = "converted"
        opp.save()

        return {
            "success": True,
            "opportunity_id": opp.id,
            "opportunity_code": opp.full_code,
            "project_id": project.id,
            "project_code": project.code,
            "message": f"Opportunity {opp.full_code} converted directly to project {project.code}.",
        }
