"""
Proposal Management Tools for AI Agents.

Provides tools for:
- Getting proposal details and version history
- Creating versioned revisions (never overwrite)
- Comparing versions
- Duplicating proposals for other locations
- Checking readiness and routing for review
- Approving and rejecting proposals
- Getting pricing references from past work
"""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q


# =============================================================================
# GET PROPOSAL DETAILS
# =============================================================================


class GetProposalDetailsInput(BaseModel):
    proposal_identifier: str = Field(description="Proposal ID or the linked project code/ID")
    include_versions: bool = Field(default=True, description="Whether to include version history")


class GetProposalDetailsTool(BaseTool):
    """
    Get full proposal details including version history.
    Use to review what's in a proposal before making changes.
    """

    name: str = "get_proposal_details"
    description: str = """
    Get full details of a proposal including version history.
    Accepts proposal ID or the project code/ID it belongs to.
    Returns: proposal fields, status, version count, and recent versions.
    """
    args_schema: Type[BaseModel] = GetProposalDetailsInput

    def _run(self, proposal_identifier: str, include_versions: bool = True) -> Dict[str, Any]:
        return self._get_sync(proposal_identifier, include_versions)

    async def _arun(self, proposal_identifier: str, include_versions: bool = True) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(proposal_identifier, include_versions)

    def _get_sync(self, proposal_identifier: str, include_versions: bool) -> Dict[str, Any]:
        from project.models import ProjectProposal, ProposalVersion

        proposal = None

        if proposal_identifier.isdigit():
            proposal = ProjectProposal.objects.filter(id=int(proposal_identifier)).first()

        if not proposal:
            # Try via project code
            from project.models import Project
            project = Project.objects.filter(
                Q(code__icontains=proposal_identifier) | Q(id=proposal_identifier if proposal_identifier.isdigit() else 0)
            ).first()
            if project:
                proposal = ProjectProposal.objects.filter(project=project).first()

        if not proposal:
            return {"error": f"Proposal not found for identifier: {proposal_identifier}"}

        result = {
            "id": proposal.id,
            "project_id": proposal.project_id,
            "project_code": proposal.project.code if proposal.project else None,
            "project_name": proposal.project.name[:60] if proposal.project else None,
            "status": proposal.status,
            "est_price": float(proposal.est_price) if proposal.est_price else None,
            "est_delivery_date": str(proposal.est_delivery_date) if proposal.est_delivery_date else None,
            "url": proposal.url,
            "num_allowed_task_revisions": proposal.num_allowed_task_revisions,
        }

        if include_versions:
            versions = ProposalVersion.objects.filter(proposal=proposal).order_by("-version_number")[:5]
            result["version_count"] = ProposalVersion.objects.filter(proposal=proposal).count()
            result["versions"] = [
                {
                    "id": v.id,
                    "version_number": v.version_number,
                    "status": v.status,
                    "est_price": float(v.est_price) if v.est_price else None,
                    "est_delivery_date": str(v.est_delivery_date) if v.est_delivery_date else None,
                    "change_summary": v.change_summary[:100] if v.change_summary else None,
                    "proposal_title": v.proposal_title or None,
                    "phases_count": len(v.phases) if v.phases else 0,
                    "has_fee_schedule": bool(v.fee_schedule),
                    "has_terms": bool(v.terms),
                    "created_at": str(v.created_at.date()),
                }
                for v in versions
            ]

        result["_context_update"] = {
            "proposal": {"id": proposal.id, "project_id": proposal.project_id}
        }
        return result


# =============================================================================
# CREATE PROPOSAL VERSION (REVISION)
# =============================================================================


class CreateProposalVersionInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to create a new version for")
    change_summary: str = Field(description="What changed from the previous version")
    change_reason: str = Field(default="", description="Why this version was created")
    est_price: Optional[float] = Field(default=None, description="New estimated price")
    est_delivery_date: Optional[str] = Field(default=None, description="New delivery date YYYY-MM-DD")
    scope_notes: str = Field(default="", description="Updated scope description and notes")
    line_items: Optional[List[Dict]] = Field(default=None, description="Updated line items list")
    # Full proposal document fields
    proposal_title: str = Field(default="", description="Document title (e.g. 'MSHB - New Brand Development')")
    intro_letter: str = Field(default="", description="Personalized opening letter")
    opportunity_summary: str = Field(default="", description="What the client needs and why")
    approach: str = Field(default="", description="Strategy / methodology narrative")
    objectives: Optional[List[str]] = Field(default=None, description='List of objectives, e.g. ["Modernize brand", "Create identity system"]')
    phases: Optional[List[Dict]] = Field(default=None, description='Phased scope of work with pricing, e.g. [{"name": "Naming", "description": "...", "includes": [...], "deliverables": [...], "price": 25000}]')
    timeline_summary: str = Field(default="", description="Duration, cadence, revision rounds")
    timeline_weeks: Optional[int] = Field(default=None, description="Total estimated weeks")
    revision_rounds: Optional[int] = Field(default=None, description="Included revision rounds")
    fee_schedule: Optional[List[Dict]] = Field(default=None, description='Payment milestones, e.g. [{"milestone": "Kickoff", "percent": 40, "amount": 44000}]')
    terms: str = Field(default="", description="Legal terms, assumptions, scope limits")
    hourly_rate: Optional[float] = Field(default=None, description="Hourly rate for out-of-scope work")


class CreateProposalVersionTool(BaseTool):
    """
    Create a new versioned snapshot of a proposal.
    NEVER overwrites previous versions — always creates a new one.
    Requires HITL approval.
    """

    name: str = "create_proposal_version"
    description: str = """
    Create a new versioned revision of a proposal.
    Snapshots current state + changes into a new ProposalVersion record.
    Never overwrites the previous version — full audit trail preserved.
    """
    args_schema: Type[BaseModel] = CreateProposalVersionInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        proposal_id: int,
        change_summary: str,
        change_reason: str = "",
        est_price: Optional[float] = None,
        est_delivery_date: Optional[str] = None,
        scope_notes: str = "",
        line_items: Optional[List[Dict]] = None,
        proposal_title: str = "",
        intro_letter: str = "",
        opportunity_summary: str = "",
        approach: str = "",
        objectives: Optional[List[str]] = None,
        phases: Optional[List[Dict]] = None,
        timeline_summary: str = "",
        timeline_weeks: Optional[int] = None,
        revision_rounds: Optional[int] = None,
        fee_schedule: Optional[List[Dict]] = None,
        terms: str = "",
        hourly_rate: Optional[float] = None,
    ) -> Dict[str, Any]:
        from project.models import ProjectProposal, ProposalVersion

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        # Determine next version number
        last_version = ProposalVersion.objects.filter(proposal=proposal).order_by("-version_number").first()
        next_version = (last_version.version_number + 1) if last_version else 1

        # Mark previous latest as superseded
        if last_version and last_version.status not in ("approved", "rejected"):
            last_version.status = "superseded"
            last_version.save(update_fields=["status"])

        version = ProposalVersion(
            proposal=proposal,
            version_number=next_version,
            change_summary=change_summary,
            change_reason=change_reason,
            scope_notes=scope_notes,
            line_items=line_items or [],
            proposal_title=proposal_title,
            intro_letter=intro_letter,
            opportunity_summary=opportunity_summary,
            approach=approach,
            objectives=objectives or [],
            phases=phases or [],
            timeline_summary=timeline_summary,
            fee_schedule=fee_schedule or [],
            terms=terms,
        )
        if est_price is not None:
            version.est_price = est_price
        if est_delivery_date:
            from datetime import date as date_type
            try:
                version.est_delivery_date = date_type.fromisoformat(est_delivery_date)
            except ValueError:
                pass
        if timeline_weeks is not None:
            version.timeline_weeks = timeline_weeks
        if revision_rounds is not None:
            version.revision_rounds = revision_rounds
        if hourly_rate is not None:
            version.hourly_rate = hourly_rate
        version.save()

        return {
            "success": True,
            "version_id": version.id,
            "version_number": version.version_number,
            "proposal_id": proposal.id,
            "status": version.status,
            "message": f"Proposal version {version.version_number} created successfully.",
        }


# =============================================================================
# COMPARE PROPOSAL VERSIONS
# =============================================================================


class CompareVersionsInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal")
    version_a: int = Field(description="First version number to compare")
    version_b: int = Field(description="Second version number to compare")


class CompareVersionsTool(BaseTool):
    """
    Compare two versions of a proposal to see what changed.
    Read-only — shows price diff, date diff, and scope changes.
    """

    name: str = "compare_proposal_versions"
    description: str = """
    Compare two versions of a proposal side-by-side.
    Shows: price changes, delivery date changes, scope note changes, line item diffs.
    Read-only — does not modify anything.
    """
    args_schema: Type[BaseModel] = CompareVersionsInput

    def _run(self, proposal_id: int, version_a: int, version_b: int) -> Dict[str, Any]:
        return self._compare_sync(proposal_id, version_a, version_b)

    async def _arun(self, proposal_id: int, version_a: int, version_b: int) -> Dict[str, Any]:
        return await sync_to_async(self._compare_sync)(proposal_id, version_a, version_b)

    def _compare_sync(self, proposal_id: int, version_a: int, version_b: int) -> Dict[str, Any]:
        from project.models import ProposalVersion

        va = ProposalVersion.objects.filter(proposal_id=proposal_id, version_number=version_a).first()
        vb = ProposalVersion.objects.filter(proposal_id=proposal_id, version_number=version_b).first()

        if not va:
            return {"error": f"Version {version_a} not found for proposal {proposal_id}"}
        if not vb:
            return {"error": f"Version {version_b} not found for proposal {proposal_id}"}

        price_a = float(va.est_price) if va.est_price else None
        price_b = float(vb.est_price) if vb.est_price else None
        price_diff = None
        if price_a is not None and price_b is not None:
            price_diff = round(price_b - price_a, 2)

        return {
            "proposal_id": proposal_id,
            "version_a": {
                "number": va.version_number,
                "status": va.status,
                "est_price": price_a,
                "est_delivery_date": str(va.est_delivery_date) if va.est_delivery_date else None,
                "scope_notes": va.scope_notes[:200] if va.scope_notes else None,
                "line_item_count": len(va.line_items),
            },
            "version_b": {
                "number": vb.version_number,
                "status": vb.status,
                "est_price": price_b,
                "est_delivery_date": str(vb.est_delivery_date) if vb.est_delivery_date else None,
                "scope_notes": vb.scope_notes[:200] if vb.scope_notes else None,
                "line_item_count": len(vb.line_items),
            },
            "diff": {
                "price_change": price_diff,
                "price_change_pct": round((price_diff / price_a) * 100, 1) if price_a and price_diff else None,
                "delivery_date_changed": va.est_delivery_date != vb.est_delivery_date,
                "scope_changed": va.scope_notes != vb.scope_notes,
                "line_items_changed": va.line_items != vb.line_items,
                "phases_changed": va.phases != vb.phases,
                "objectives_changed": va.objectives != vb.objectives,
                "fee_schedule_changed": va.fee_schedule != vb.fee_schedule,
                "terms_changed": va.terms != vb.terms,
                "change_summary": vb.change_summary or "No summary provided",
                "change_reason": vb.change_reason or "No reason provided",
            },
        }


# =============================================================================
# CHECK PROPOSAL READINESS
# =============================================================================


class CheckProposalReadinessInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to check")


class CheckProposalReadinessTool(BaseTool):
    """
    Verify a proposal has all required information before sending to the client.
    Checks: pricing, delivery date, URL, scope, product references.
    Read-only.
    """

    name: str = "check_proposal_readiness"
    description: str = """
    Check if a proposal is complete and ready to send to the client.
    Verifies: est_price, est_delivery_date, URL, version history, scope notes.
    Returns: ready / incomplete with a checklist.
    Read-only.
    """
    args_schema: Type[BaseModel] = CheckProposalReadinessInput

    def _run(self, proposal_id: int) -> Dict[str, Any]:
        return self._check_sync(proposal_id)

    async def _arun(self, proposal_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._check_sync)(proposal_id)

    def _check_sync(self, proposal_id: int) -> Dict[str, Any]:
        from project.models import ProjectProposal, ProposalVersion

        try:
            proposal = ProjectProposal.objects.select_related("project").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        latest_version = ProposalVersion.objects.filter(proposal=proposal).order_by("-version_number").first()

        checks = {
            "has_price": bool(proposal.est_price),
            "has_delivery_date": bool(proposal.est_delivery_date),
            "has_proposal_url": bool(proposal.url),
            "project_in_progress": proposal.project.status not in ("pending", "cancelled", "archived") if proposal.project else False,
            "has_version_history": latest_version is not None,
            "latest_version_not_rejected": latest_version.status != "rejected" if latest_version else True,
        }

        if latest_version:
            checks["latest_has_scope"] = bool(latest_version.scope_notes)
            checks["has_phases"] = bool(latest_version.phases)
            checks["has_fee_schedule"] = bool(latest_version.fee_schedule)
        else:
            checks["latest_has_scope"] = False
            checks["has_phases"] = False
            checks["has_fee_schedule"] = False

        passed = sum(1 for v in checks.values() if v)
        total = len(checks)
        missing = [k.replace("_", " ") for k, v in checks.items() if not v]

        return {
            "proposal_id": proposal_id,
            "readiness": "ready" if not missing else "incomplete",
            "score": f"{passed}/{total}",
            "checks": checks,
            "missing": missing,
            "recommendation": (
                "Proposal is ready to send to client."
                if not missing
                else f"Still needed before sending: {', '.join(missing)}"
            ),
        }


# =============================================================================
# DUPLICATE PROPOSAL FOR ANOTHER LOCATION
# =============================================================================


class DuplicateProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to duplicate")
    target_project_id: int = Field(description="ID of the target project (for the new location/subsidiary)")
    change_notes: str = Field(default="", description="Notes about what differs for this location")


class DuplicateProposalTool(BaseTool):
    """
    Duplicate a proposal for another location or subsidiary.
    Creates a new ProposalVersion on the target project's proposal with copied line items.
    Requires HITL approval.
    """

    name: str = "duplicate_proposal"
    description: str = """
    Duplicate a proposal's latest version for a different project (location/subsidiary).
    Copies line items, pricing, and scope into a new version on the target proposal.
    Use when same work is needed for multiple client locations.
    """
    args_schema: Type[BaseModel] = DuplicateProposalInput

    def _run(self, proposal_id: int, target_project_id: int, change_notes: str = "") -> Dict[str, Any]:
        return self._duplicate_sync(proposal_id, target_project_id, change_notes)

    async def _arun(self, proposal_id: int, target_project_id: int, change_notes: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._duplicate_sync)(proposal_id, target_project_id, change_notes)

    def _duplicate_sync(self, proposal_id: int, target_project_id: int, change_notes: str) -> Dict[str, Any]:
        from project.models import ProjectProposal, ProposalVersion

        try:
            source = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Source proposal {proposal_id} not found"}

        try:
            target_proposal = ProjectProposal.objects.get(project_id=target_project_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"No proposal found for target project {target_project_id}"}

        source_version = ProposalVersion.objects.filter(proposal=source).order_by("-version_number").first()
        last_target = ProposalVersion.objects.filter(proposal=target_proposal).order_by("-version_number").first()
        next_version = (last_target.version_number + 1) if last_target else 1

        sv = source_version  # shorthand
        new_version = ProposalVersion(
            proposal=target_proposal,
            version_number=next_version,
            change_summary=f"Duplicated from proposal {proposal_id}" + (f" — {change_notes}" if change_notes else ""),
            change_reason="Location duplication",
            scope_notes=sv.scope_notes if sv else "",
            line_items=sv.line_items if sv else [],
            est_price=sv.est_price if sv else None,
            est_delivery_date=sv.est_delivery_date if sv else None,
            proposal_title=sv.proposal_title if sv else "",
            intro_letter=sv.intro_letter if sv else "",
            opportunity_summary=sv.opportunity_summary if sv else "",
            approach=sv.approach if sv else "",
            objectives=sv.objectives if sv else [],
            phases=sv.phases if sv else [],
            timeline_summary=sv.timeline_summary if sv else "",
            timeline_weeks=sv.timeline_weeks if sv else None,
            revision_rounds=sv.revision_rounds if sv else None,
            fee_schedule=sv.fee_schedule if sv else [],
            terms=sv.terms if sv else "",
            hourly_rate=sv.hourly_rate if sv else None,
        )
        new_version.save()

        return {
            "success": True,
            "new_version_id": new_version.id,
            "version_number": new_version.version_number,
            "target_proposal_id": target_proposal.id,
            "target_project_id": target_project_id,
            "message": f"Proposal duplicated to project {target_project_id} as version {new_version.version_number}.",
        }


# =============================================================================
# ROUTE PROPOSAL FOR REVIEW
# =============================================================================


class RouteForReviewInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to route for review")
    review_teams: List[str] = Field(
        description="Teams/roles that need to review: merch, sourcing, production, finance, leadership"
    )
    due_date: Optional[str] = Field(default=None, description="Review deadline YYYY-MM-DD")
    notes: str = Field(default="", description="Notes for the review team")


class RouteForReviewTool(BaseTool):
    """
    Route a proposal for internal team review by creating review tasks.
    Requires HITL approval.
    """

    name: str = "route_proposal_for_review"
    description: str = """
    Route a proposal for internal review by creating a review task for each requested team.
    Teams: merch, sourcing, production, finance, leadership.
    Returns list of created review task IDs.
    """
    args_schema: Type[BaseModel] = RouteForReviewInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._route_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._route_sync)(**kwargs)

    def _route_sync(
        self,
        proposal_id: int,
        review_teams: List[str],
        due_date: Optional[str] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        from project.models import ProjectProposal

        try:
            proposal = ProjectProposal.objects.select_related("project").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        if not proposal.project:
            return {"error": "Proposal has no linked project — cannot create review tasks"}

        from project.models import Task
        from django.utils import timezone

        created_tasks = []
        for team in review_teams:
            task = Task(
                project=proposal.project,
                name=f"[Review] Proposal review — {team.title()} team",
                description=(
                    f"Please review the proposal for {proposal.project.name}.\n"
                    f"Proposal ID: {proposal_id}\n"
                    + (f"Notes: {notes}" if notes else "")
                ),
                priority=2,
            )
            if due_date:
                from datetime import date as date_type
                try:
                    task.due_at = date_type.fromisoformat(due_date)
                except ValueError:
                    pass
            task.save()
            created_tasks.append({"task_id": task.id, "team": team, "task_name": task.name})

        return {
            "success": True,
            "proposal_id": proposal_id,
            "review_tasks_created": len(created_tasks),
            "tasks": created_tasks,
            "message": f"Created {len(created_tasks)} review task(s) for proposal {proposal_id}.",
        }


# =============================================================================
# APPROVE PROPOSAL
# =============================================================================


class ApproveProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to approve")
    notes: str = Field(default="", description="Approval notes or conditions")


class ApproveProposalTool(BaseTool):
    """
    Approve a proposal, changing its status to 'approved'.
    High impact — requires HITL confirmation.
    """

    name: str = "approve_proposal"
    description: str = """
    Approve a proposal — sets status to 'approved'.
    This is a high-impact action and requires confirmation.
    Optionally attach approval notes.
    """
    args_schema: Type[BaseModel] = ApproveProposalInput

    def _run(self, proposal_id: int, notes: str = "") -> Dict[str, Any]:
        return self._approve_sync(proposal_id, notes)

    async def _arun(self, proposal_id: int, notes: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._approve_sync)(proposal_id, notes)

    def _approve_sync(self, proposal_id: int, notes: str) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from project.constants import ProjectProposalStatusChoices

        try:
            proposal = ProjectProposal.objects.select_related("project").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        proposal.status = ProjectProposalStatusChoices.APPROVED
        proposal.save()

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "project_id": proposal.project_id,
            "message": f"Proposal {proposal_id} approved. Project is now ready for kickoff.",
        }


# =============================================================================
# REJECT PROPOSAL
# =============================================================================


class RejectProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to reject")
    reason: str = Field(description="Reason for rejection (required)")
    request_revision: bool = Field(default=False, description="True to automatically flag for revision")


class RejectProposalTool(BaseTool):
    """
    Reject a proposal with a required reason. Optionally flags for revision.
    Requires HITL confirmation.
    """

    name: str = "reject_proposal"
    description: str = """
    Reject a proposal — sets status to 'rejected' with a reason.
    Optionally set request_revision=True to indicate a revised version is expected.
    Requires a reason for rejection.
    """
    args_schema: Type[BaseModel] = RejectProposalInput

    def _run(self, proposal_id: int, reason: str, request_revision: bool = False) -> Dict[str, Any]:
        return self._reject_sync(proposal_id, reason, request_revision)

    async def _arun(self, proposal_id: int, reason: str, request_revision: bool = False) -> Dict[str, Any]:
        return await sync_to_async(self._reject_sync)(proposal_id, reason, request_revision)

    def _reject_sync(self, proposal_id: int, reason: str, request_revision: bool) -> Dict[str, Any]:
        from project.models import ProjectProposal, ProposalVersion
        from project.constants import ProjectProposalStatusChoices

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        proposal.status = ProjectProposalStatusChoices.REJECTED
        proposal.save()

        # Mark the latest draft version as rejected
        latest = ProposalVersion.objects.filter(proposal=proposal, status="draft").order_by("-version_number").first()
        if latest:
            latest.status = "rejected"
            latest.save(update_fields=["status"])

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "reason": reason,
            "revision_requested": request_revision,
            "message": (
                f"Proposal {proposal_id} rejected. Reason: {reason}."
                + (" A revised version is expected." if request_revision else "")
            ),
        }


# =============================================================================
# GET PRICING REFERENCES
# =============================================================================


class GetPricingReferencesInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    opportunity_type: Optional[str] = Field(default=None, description="Filter by type: merchandise, design, print, etc.")
    limit: int = Field(default=5, description="Max past proposals to return")


class GetPricingReferencesTool(BaseTool):
    """
    Retrieve historical pricing from past approved proposals.
    Use when preparing a new proposal to reference comparable past work.
    Read-only.
    """

    name: str = "get_pricing_references"
    description: str = """
    Get historical pricing from past approved proposals for reference.
    Optionally filter by client or project type.
    Use this when building a new proposal to see what similar work cost in the past.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetPricingReferencesInput

    def _run(self, client_id: Optional[int] = None, opportunity_type: Optional[str] = None, limit: int = 5) -> Dict[str, Any]:
        return self._get_sync(client_id, opportunity_type, min(limit, 10))

    async def _arun(self, client_id: Optional[int] = None, opportunity_type: Optional[str] = None, limit: int = 5) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id, opportunity_type, min(limit, 10))

    def _get_sync(self, client_id: Optional[int], opportunity_type: Optional[str], limit: int) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from project.constants import ProjectProposalStatusChoices

        qs = ProjectProposal.objects.filter(
            status=ProjectProposalStatusChoices.APPROVED
        ).select_related("project", "project__client").order_by("-approved_at")

        if client_id:
            qs = qs.filter(project__client_id=client_id)

        if opportunity_type:
            qs = qs.filter(opportunities__opportunity_type=opportunity_type)

        references = []
        for proposal in qs[:limit]:
            project = proposal.project
            references.append({
                "proposal_id": proposal.id,
                "project_name": project.name[:50] if project else None,
                "project_code": project.code if project else None,
                "client": project.client.name if project and project.client else None,
                "est_price": float(proposal.est_price) if proposal.est_price else None,
                "est_delivery_date": str(proposal.est_delivery_date) if proposal.est_delivery_date else None,
                "approved_at": str(proposal.approved_at.date()) if proposal.approved_at else None,
            })

        if not references:
            return {"message": "No approved proposals found for pricing reference.", "count": 0}

        return {
            "count": len(references),
            "references": references,
            "note": "All prices are from previously approved proposals and should be used as reference only.",
        }
