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

from ai_agents.tools._scope import (
    client_must,
    client_owns,
    get_acting_user,
    is_client,
    scope_queryset_for_user,
)


def _deny_client_proposal_write() -> Optional[Dict[str, Any]]:
    """Uniform 'no client writes' guard for every proposal write tool.

    Proposal drafting/revision/approval stays with LFB's internal team in MVP.
    The client-facing interaction surface for a proposal happens elsewhere
    (HITL approval UI, Qwilr link).
    """
    denied = client_must()
    if denied:
        return {"success": False, "error": denied}
    return None


def _proposal_access_denied(proposal) -> Optional[Dict[str, Any]]:
    """Check a proposal instance is visible to the acting user.

    Proposal has two possible ownership paths:
    - `client` (direct FK, falls back to project.client)
    - `project.client` (when proposal is linked to a project)
    We try both.

    For quoting.Proposal, ownership is through quote.client.
    """
    if proposal is None:
        return None
    acting = get_acting_user()
    if not is_client(acting):
        return None

    # Try quoting.Proposal path (has .quote.client)
    if hasattr(proposal, "quote"):
        try:
            owner = getattr(proposal.quote, "client", None)
            if owner and getattr(owner, "id", None) == getattr(acting, "id", None):
                return None
            return {"error": "Proposal not found"}
        except Exception:
            pass

    # Try ProjectProposal path
    try:
        owner = getattr(proposal, "client", None) or (
            getattr(proposal, "project", None).client
            if getattr(proposal, "project", None) is not None
            else None
        )
    except Exception:
        owner = None
    if owner is None or getattr(owner, "id", None) != getattr(acting, "id", None):
        return {"error": "Proposal not found"}
    return None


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

        # --- Fallback: check quoting.Proposal ---
        if not proposal:
            from quoting.models import Proposal as QuotingProposal
            if proposal_identifier.isdigit():
                qp = QuotingProposal.objects.filter(id=int(proposal_identifier)).first()
                if qp:
                    return self._get_quoting_proposal_sync(qp, include_versions)
            # Try by quote code (e.g. QT-00001)
            from quoting.models import Quote
            quote = Quote.objects.filter(
                Q(code__icontains=proposal_identifier)
            ).first()
            if quote:
                try:
                    qp = quote.proposal
                    return self._get_quoting_proposal_sync(qp, include_versions)
                except QuotingProposal.DoesNotExist:
                    pass

        if not proposal:
            return {"error": f"Proposal not found for identifier: {proposal_identifier}"}

        # Ownership gate — CLIENT users only see their own proposals.
        if (denied := _proposal_access_denied(proposal)):
            return denied

        client = proposal.effective_client
        result = {
            "id": proposal.id,
            "title": proposal.title,
            "proposal_type": proposal.proposal_type,
            "status": proposal.status,
            "client_id": getattr(client, "id", None),
            "client_name": getattr(client, "name", "") if client else None,
            "client_email": getattr(client, "email", "") if client else None,
            "project_id": proposal.project_id,
            "project_code": proposal.project.code if proposal.project else None,
            "project_name": proposal.project.name[:60] if proposal.project else None,
            "est_price": float(proposal.est_price) if proposal.est_price else None,
            "est_delivery_date": str(proposal.est_delivery_date) if proposal.est_delivery_date else None,
            "url": proposal.url,
            "num_allowed_task_revisions": proposal.num_allowed_task_revisions,
            # Qwilr state
            "qwilr_page_id": proposal.qwilr_page_id or "",
            "qwilr_published_url": proposal.qwilr_published_url or "",
            "qwilr_template_id": proposal.qwilr_template_id or "",
            "qwilr_version": proposal.qwilr_version,
            # Lifecycle timestamps
            "timestamps": {
                "draft_at": str(proposal.draft_at) if proposal.draft_at else None,
                "in_progress_at": str(proposal.in_progress_at) if proposal.in_progress_at else None,
                "ready_at": str(proposal.ready_at) if proposal.ready_at else None,
                "sent_at": str(proposal.sent_at) if proposal.sent_at else None,
                "revision_requested_at": str(proposal.revision_requested_at) if proposal.revision_requested_at else None,
                "revised_at": str(proposal.revised_at) if proposal.revised_at else None,
                "re_sent_at": str(proposal.re_sent_at) if proposal.re_sent_at else None,
                "won_at": str(proposal.won_at) if proposal.won_at else None,
                "lost_at": str(proposal.lost_at) if proposal.lost_at else None,
                "archived_at": str(proposal.archived_at) if proposal.archived_at else None,
                # legacy
                "pending_at": str(proposal.pending_at) if proposal.pending_at else None,
                "approved_at": str(proposal.approved_at) if proposal.approved_at else None,
                "rejected_at": str(proposal.rejected_at) if proposal.rejected_at else None,
                "review_at": str(proposal.review_at) if proposal.review_at else None,
            },
            "source": "project",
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

    def _get_quoting_proposal_sync(self, qp, include_versions: bool) -> Dict[str, Any]:
        """Return details for a quoting.models.Proposal (Quote-based)."""
        from quoting.models import Quote

        if denied := _proposal_access_denied(qp):
            return denied

        quote = qp.quote
        client = quote.client

        result = {
            "id": qp.id,
            "title": quote.title or f"Proposal {qp.id}",
            "proposal_type": None,
            "status": qp.status,
            "client_id": getattr(client, "id", None),
            "client_name": getattr(client, "name", "") if client else None,
            "client_email": qp.client_email,
            "project_id": quote.project_id if quote.project else None,
            "project_code": quote.project.code if quote.project else None,
            "project_name": quote.project.name[:60] if quote.project else None,
            "est_price": float(quote.total) if quote.total else None,
            "est_delivery_date": str(quote.expiry_date) if quote.expiry_date else None,
            "url": "",
            "num_allowed_task_revisions": None,
            # Qwilr state (not applicable)
            "qwilr_page_id": "",
            "qwilr_published_url": "",
            "qwilr_template_id": "",
            "qwilr_version": 0,
            # Lifecycle timestamps
            "timestamps": {
                "sent_at": str(qp.sent_at) if qp.sent_at else None,
                "approved_at": str(qp.approved_at) if qp.approved_at else None,
                "rejected_at": str(qp.rejected_at) if qp.rejected_at else None,
                "draft_at": None,
                "in_progress_at": None,
                "ready_at": None,
                "revision_requested_at": None,
                "revised_at": None,
                "re_sent_at": None,
                "won_at": None,
                "lost_at": None,
                "archived_at": None,
                "pending_at": None,
                "review_at": None,
            },
            "quote_code": quote.code,
            "quote_status": quote.status,
            "quote_subtotal": float(quote.subtotal) if quote.subtotal else None,
            "quote_shipping": float(quote.shipping_estimate) if quote.shipping_estimate else None,
            "quote_tax": float(quote.tax_amount) if quote.tax_amount else None,
            "quote_total": float(quote.total) if quote.total else None,
            "is_password_protected": qp.is_password_protected,
            "expiry_date": str(qp.expiry_date) if qp.expiry_date else None,
            "source": "quoting",
        }

        if include_versions:
            result["version_count"] = 0
            result["versions"] = []

        result["_context_update"] = {
            "proposal": {"id": qp.id, "project_id": quote.project_id if quote.project else None}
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

        if (denied := _deny_client_proposal_write()):
            return denied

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
        from project.models import ProjectProposal, ProposalVersion

        # Confirm the CLIENT owns this proposal before showing version diffs.
        proposal = ProjectProposal.objects.filter(id=proposal_id).first()
        if (denied := _proposal_access_denied(proposal)):
            return denied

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
        from project.constants import OpportunityTypeChoices
        from project.models import ProjectProposal, ProposalVersion

        try:
            proposal = ProjectProposal.objects.select_related("project", "client").get(
                id=proposal_id
            )
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}
        if (denied := _proposal_access_denied(proposal)):
            return denied

        latest_version = (
            ProposalVersion.objects.filter(proposal=proposal)
            .order_by("-version_number")
            .first()
        )

        is_merchandise = proposal.proposal_type == OpportunityTypeChoices.MERCHANDISE

        # Core fields every proposal needs before send.
        checks: Dict[str, bool] = {
            "has_client": proposal.effective_client is not None,
            "has_title": bool(proposal.title or (latest_version and latest_version.proposal_title)),
            "has_proposal_type": bool(proposal.proposal_type),
            "has_delivery_date": bool(
                proposal.est_delivery_date
                or (latest_version and latest_version.est_delivery_date)
            ),
            "has_price": bool(
                proposal.est_price
                or (latest_version and latest_version.est_price)
            ),
            "has_version_history": latest_version is not None,
        }

        # Type-specific content checks.
        if latest_version:
            if is_merchandise:
                line_items_payload = latest_version.line_items
                if isinstance(line_items_payload, dict):
                    merch_lines = line_items_payload.get("line_items") or []
                elif isinstance(line_items_payload, list):
                    merch_lines = line_items_payload
                else:
                    merch_lines = []
                checks["has_line_items"] = bool(merch_lines)
            else:
                checks["has_phases"] = bool(latest_version.phases)
                checks["has_fee_schedule"] = bool(latest_version.fee_schedule)
            checks["latest_version_not_rejected"] = (
                latest_version.status != "rejected"
            )
        else:
            if is_merchandise:
                checks["has_line_items"] = False
            else:
                checks["has_phases"] = False
                checks["has_fee_schedule"] = False
            checks["latest_version_not_rejected"] = False

        # Informational — NOT counted as blocking. Caller can decide.
        info = {
            "qwilr_pushed": bool(proposal.qwilr_page_id),
            "qwilr_url": proposal.qwilr_published_url or proposal.url or "",
            "linked_project_id": proposal.project_id,
        }

        passed = sum(1 for v in checks.values() if v)
        total = len(checks)
        missing = [k.replace("_", " ") for k, v in checks.items() if not v]

        return {
            "proposal_id": proposal_id,
            "proposal_type": proposal.proposal_type,
            "status": proposal.status,
            "readiness": "ready" if not missing else "incomplete",
            "score": f"{passed}/{total}",
            "checks": checks,
            "missing": missing,
            "info": info,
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

        if (denied := _deny_client_proposal_write()):
            return denied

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

        if (denied := _deny_client_proposal_write()):
            return denied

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
        from project.constants import ProjectProposalStatusChoices as S
        from project.services.proposal_state_machine import (
            advance,
            IllegalTransitionError,
        )

        if (denied := _deny_client_proposal_write()):
            return denied

        try:
            proposal = ProjectProposal.objects.select_related("project").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        try:
            advance(proposal, S.WON, reason=notes or "approved")
        except IllegalTransitionError as e:
            return {"error": str(e)}

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "project_id": proposal.project_id,
            "message": (
                f"Proposal {proposal_id} won. "
                f"Project {proposal.project.code if proposal.project else ''} "
                f"created and ready for kickoff."
            ).strip(),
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
        from project.constants import ProjectProposalStatusChoices as S
        from project.services.proposal_state_machine import (
            advance,
            IllegalTransitionError,
        )

        if (denied := _deny_client_proposal_write()):
            return denied

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        target = S.REVISION_REQUESTED if request_revision else S.LOST
        try:
            advance(proposal, target, reason=reason)
        except IllegalTransitionError as e:
            return {"error": str(e)}

        # Mark the latest draft version as rejected (legacy behaviour).
        latest = ProposalVersion.objects.filter(
            proposal=proposal, status="draft"
        ).order_by("-version_number").first()
        if latest and not request_revision:
            latest.status = "rejected"
            latest.save(update_fields=["status"])

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "reason": reason,
            "revision_requested": request_revision,
            "message": (
                f"Proposal {proposal_id} marked {proposal.status}. Reason: {reason}."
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
        from project.constants import ProjectProposalStatusChoices as S

        # Cross-client pricing reference is an internal tool for proposal
        # drafting. A CLIENT has no use for other clients' historic prices.
        acting = get_acting_user()
        if is_client(acting):
            return {
                "message": "Pricing references aren't available from your portal.",
                "count": 0,
            }

        # Include both legacy APPROVED and new WON so historical refs keep working.
        qs = ProjectProposal.objects.filter(
            status__in=[S.APPROVED, S.WON]
        ).select_related("project", "project__client").order_by("-approved_at", "-won_at")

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


# =============================================================================
# CREATE STANDALONE PROPOSAL (no project yet — client + type only)
# =============================================================================


class CreateStandaloneProposalInput(BaseModel):
    client_id: int = Field(description="User ID of the client this proposal is for")
    title: str = Field(description="Proposal title, e.g. 'SeoulSpice Q3 Merch Program'")
    proposal_type: str = Field(
        description="One of: merchandise, design, print, branding, website, photography, other"
    )
    est_delivery_date: Optional[str] = Field(
        default=None, description="Optional target delivery date (YYYY-MM-DD)"
    )
    num_allowed_task_revisions: int = Field(
        default=3, description="Revision rounds included in the engagement"
    )


class CreateStandaloneProposalTool(BaseTool):
    """
    Create a new standalone ProjectProposal for a client. No Project yet —
    the project is auto-created when the proposal is Won.
    Requires HITL approval.
    """

    name: str = "create_standalone_proposal"
    description: str = (
        "Create a new proposal for a client BEFORE any project exists. "
        "Input: client_id, title, proposal_type (merchandise/design/print/branding/website/photography/other). "
        "Starts in DRAFT status. The project is auto-created when the proposal is Won."
    )
    args_schema: Type[BaseModel] = CreateStandaloneProposalInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._create_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._create_sync)(**kwargs)

    def _create_sync(
        self,
        client_id: int,
        title: str,
        proposal_type: str,
        est_delivery_date: Optional[str] = None,
        num_allowed_task_revisions: int = 3,
    ) -> Dict[str, Any]:
        from datetime import date as date_type
        from user.models import User
        from project.models import ProjectProposal
        from project.constants import (
            OpportunityTypeChoices,
            ProjectProposalStatusChoices as S,
        )

        if (denied := _deny_client_proposal_write()):
            return denied

        valid_types = {c for c, _ in OpportunityTypeChoices.choices}
        if proposal_type not in valid_types:
            return {
                "error": f"Invalid proposal_type '{proposal_type}'. "
                f"Must be one of: {sorted(valid_types)}"
            }

        client = User.objects.filter(id=client_id).first()
        if client is None:
            return {"error": f"Client {client_id} not found"}

        delivery = None
        if est_delivery_date:
            try:
                delivery = date_type.fromisoformat(est_delivery_date)
            except ValueError:
                return {"error": f"Invalid est_delivery_date '{est_delivery_date}'"}

        proposal = ProjectProposal.objects.create(
            client=client,
            title=title,
            proposal_type=proposal_type,
            status=S.DRAFT,
            est_delivery_date=delivery,
            num_allowed_task_revisions=num_allowed_task_revisions,
        )

        return {
            "success": True,
            "proposal_id": proposal.id,
            "status": proposal.status,
            "title": proposal.title,
            "proposal_type": proposal.proposal_type,
            "client_id": client_id,
            "message": (
                f"Proposal {proposal.id} created in DRAFT for {client.name or client.email}. "
                f"Use create_proposal_version to add the first draft content, then "
                f"advance_proposal_status to move through the lifecycle."
            ),
            "_context_update": {"proposal": {"id": proposal.id, "client_id": client_id}},
        }


# =============================================================================
# ADVANCE PROPOSAL STATUS (generic state transitions)
# =============================================================================


class AdvanceProposalStatusInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal")
    new_status: str = Field(
        description="Target status: draft, in_progress, ready, sent, "
        "revision_requested, revised, re_sent, archived. "
        "Use approve_proposal for won, reject_proposal for lost."
    )
    reason: str = Field(default="", description="Optional reason / context for the change")


class AdvanceProposalStatusTool(BaseTool):
    """
    Move a proposal through its lifecycle (anything except Won/Lost — those
    have dedicated tools). Validates the transition; blocks illegal jumps.
    Requires HITL approval.
    """

    name: str = "advance_proposal_status"
    description: str = (
        "Transition a proposal to the next lifecycle state. "
        "Valid moves include: DRAFT→IN_PROGRESS|READY, READY→SENT, "
        "SENT→REVISION_REQUESTED, REVISION_REQUESTED→REVISED, REVISED→RE_SENT. "
        "Use approve_proposal to mark Won and reject_proposal to mark Lost."
    )
    args_schema: Type[BaseModel] = AdvanceProposalStatusInput

    def _run(self, proposal_id: int, new_status: str, reason: str = "") -> Dict[str, Any]:
        return self._advance_sync(proposal_id, new_status, reason)

    async def _arun(self, proposal_id: int, new_status: str, reason: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._advance_sync)(proposal_id, new_status, reason)

    def _advance_sync(self, proposal_id: int, new_status: str, reason: str) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from project.services.proposal_state_machine import (
            advance,
            allowed_next,
            IllegalTransitionError,
        )

        if (denied := _deny_client_proposal_write()):
            return denied

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        try:
            advance(proposal, new_status, reason=reason)
        except IllegalTransitionError as e:
            return {
                "error": str(e),
                "current_status": proposal.status,
                "allowed_next": [str(s) for s in allowed_next(proposal.status)],
            }

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "message": f"Proposal {proposal_id} moved to {proposal.status}.",
        }


# =============================================================================
# PRICE MERCHANDISE PROPOSAL (read-only — produces priced line items)
# =============================================================================


class PriceMerchandiseLine(BaseModel):
    category: str = Field(description="PricingRule category, e.g. 'shirts', 'hoodies', 'hats'")
    product: str = Field(default="", description="Display name, e.g. 'Gildan 5000 T-shirt'")
    source: str = Field(default="", description="Reference price source, e.g. 'Blankstyle'")
    quantity: int = Field(description="Number of units")
    components: Dict[str, float] = Field(
        default_factory=dict,
        description="Component costs keyed by CostComponent: blank_cost, print_cost, tagging_cost, decoration_cost, item_cost",
    )
    range_price: Optional[float] = Field(
        default=None, description="Unit price for price_range rules (hats, socks)"
    )


class PriceMerchandiseProposalInput(BaseModel):
    lines: List[PriceMerchandiseLine] = Field(description="Merchandise lines to price")
    shipping_actual_cost: Optional[float] = Field(
        default=None, description="LFB's actual shipping cost (pre-markup)"
    )
    one_time_fees: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Setup or prototype fees, e.g. [{'name': 'Screen Setup', 'amount': 50}]",
    )
    labor_hours: Optional[float] = Field(default=None, description="Design / labor hours")
    labor_rate: Optional[float] = Field(default=None, description="Hourly rate, typically 200")


class PriceMerchandiseProposalTool(BaseTool):
    """
    Price a merchandise proposal using LFB's PricingRule formulas.
    Read-only — returns a priced structure ready to pass into
    create_proposal_version's `line_items` argument.
    """

    name: str = "price_merchandise_proposal"
    description: str = (
        "Price merchandise lines using LFB's PricingRule (shirts/hoodies/hats/etc). "
        "Input: product lines with category + quantity + component costs. "
        "Returns priced line_items + totals ready for create_proposal_version. Read-only."
    )
    args_schema: Type[BaseModel] = PriceMerchandiseProposalInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._price_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._price_sync)(**kwargs)

    def _price_sync(
        self,
        lines: List[Any],
        shipping_actual_cost: Optional[float] = None,
        one_time_fees: Optional[List[Dict[str, Any]]] = None,
        labor_hours: Optional[float] = None,
        labor_rate: Optional[float] = None,
    ) -> Dict[str, Any]:
        from project.services.proposal_pricing import price_merchandise

        if (denied := _deny_client_proposal_write()):
            return denied

        # Accept either dicts or pydantic models (LangChain usually passes dicts).
        normalized = [
            line.model_dump() if hasattr(line, "model_dump") else dict(line)
            for line in lines
        ]
        try:
            result = price_merchandise(
                lines=normalized,
                shipping_actual_cost=shipping_actual_cost,
                one_time_fees=one_time_fees,
                labor_hours=labor_hours,
                labor_rate=labor_rate,
            )
        except ValueError as e:
            return {"error": str(e)}
        return {"success": True, **result}


# =============================================================================
# PRICE DESIGN/DEV PROPOSAL (read-only — produces priced phases + schedule)
# =============================================================================


class PriceDesignDevPhase(BaseModel):
    name: str = Field(description="Phase name, e.g. 'Naming & Brand Positioning Sprint'")
    description: str = Field(default="", description="Phase description narrative")
    includes: List[str] = Field(
        default_factory=list, description="Bulleted list of what the phase includes"
    )
    deliverable: str = Field(default="", description="Deliverable for the phase")
    fee: float = Field(description="Phase flat fee")


class PriceDesignDevMilestone(BaseModel):
    milestone: str = Field(description="Milestone name, e.g. 'Project kickoff'")
    percent: float = Field(description="Percent of total (must sum to 100 across milestones)")


class PriceDesignDevProposalInput(BaseModel):
    phases: List[PriceDesignDevPhase] = Field(description="Phases with flat fees")
    fee_schedule_percents: Optional[List[PriceDesignDevMilestone]] = Field(
        default=None, description="Billing milestones; percents must sum to 100"
    )
    hourly_rate: Optional[float] = Field(default=200, description="Blended out-of-scope rate")


class PriceDesignDevProposalTool(BaseTool):
    """
    Price a design/development engagement (brand, website, print) by phase.
    Read-only — returns a structure ready to pass into create_proposal_version's
    `phases`, `fee_schedule`, and `hourly_rate` arguments.
    """

    name: str = "price_design_dev_proposal"
    description: str = (
        "Price a design/development engagement by phase. "
        "Input: phases with flat fees + optional fee schedule percentages (must sum to 100). "
        "Returns priced phases + fee_schedule + total + hourly_rate for create_proposal_version. Read-only."
    )
    args_schema: Type[BaseModel] = PriceDesignDevProposalInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._price_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._price_sync)(**kwargs)

    def _price_sync(
        self,
        phases: List[Any],
        fee_schedule_percents: Optional[List[Any]] = None,
        hourly_rate: Optional[float] = 200,
    ) -> Dict[str, Any]:
        from project.services.proposal_pricing import price_design_dev

        if (denied := _deny_client_proposal_write()):
            return denied

        normalized_phases = [
            p.model_dump() if hasattr(p, "model_dump") else dict(p) for p in phases
        ]
        normalized_milestones = None
        if fee_schedule_percents:
            normalized_milestones = [
                m.model_dump() if hasattr(m, "model_dump") else dict(m)
                for m in fee_schedule_percents
            ]
        try:
            result = price_design_dev(
                phases=normalized_phases,
                fee_schedule_percents=normalized_milestones,
                hourly_rate=hourly_rate,
            )
        except ValueError as e:
            return {"error": str(e)}
        return {"success": True, **result}


# =============================================================================
# LIST PROPOSALS (read-only — conversational browsing)
# =============================================================================


class ListProposalsInput(BaseModel):
    status: Optional[List[str]] = Field(
        default=None,
        description="Filter by status (list). "
        "Values: draft, in_progress, ready, sent, revision_requested, revised, "
        "re_sent, won, lost, archived (plus legacy pending/approved/rejected/review).",
    )
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    proposal_type: Optional[str] = Field(
        default=None,
        description="Filter by type: merchandise, design, print, branding, website, photography, other",
    )
    limit: int = Field(default=10, description="Max proposals to return (capped at 50)")


class ListProposalsTool(BaseTool):
    """List proposals with simple filters — the 'show my open proposals' helper.
    Read-only."""

    name: str = "list_proposals"
    description: str = (
        "List proposals with optional filters (status, client_id, proposal_type, limit). "
        "Returns a compact list with id, title, client, type, status, est_price, "
        "est_delivery_date, latest version number, qwilr_published_url. Read-only."
    )
    args_schema: Type[BaseModel] = ListProposalsInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._list_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._list_sync)(**kwargs)

    def _list_sync(
        self,
        status: Optional[List[str]] = None,
        client_id: Optional[int] = None,
        proposal_type: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from quoting.models import Proposal as QuotingProposal

        limit = max(1, min(limit or 10, 50))

        # --- ProjectProposal results ---
        qs = ProjectProposal.objects.select_related("project", "client").order_by(
            "-updated_at"
        )
        acting = get_acting_user()
        if is_client(acting):
            qs = qs.filter(Q(client_id=acting.id) | Q(project__client_id=acting.id))
        if status:
            qs = qs.filter(status__in=status)
        if client_id:
            qs = qs.filter(Q(client_id=client_id) | Q(project__client_id=client_id))
        if proposal_type:
            qs = qs.filter(proposal_type=proposal_type)

        items = []
        for proposal in qs[:limit]:
            client = proposal.effective_client
            latest = proposal.versions.order_by("-version_number").first()
            items.append(
                {
                    "id": proposal.id,
                    "title": proposal.title,
                    "proposal_type": proposal.proposal_type,
                    "status": proposal.status,
                    "client_id": getattr(client, "id", None),
                    "client_name": getattr(client, "name", "") if client else None,
                    "project_id": proposal.project_id,
                    "project_code": proposal.project.code if proposal.project else None,
                    "est_price": float(proposal.est_price) if proposal.est_price else None,
                    "est_delivery_date": str(proposal.est_delivery_date)
                    if proposal.est_delivery_date
                    else None,
                    "latest_version_number": latest.version_number if latest else None,
                    "qwilr_published_url": proposal.qwilr_published_url or "",
                    "updated_at": str(proposal.updated_at.date())
                    if proposal.updated_at
                    else None,
                    "source": "project",
                }
            )

        # --- QuotingProposal results (Quote-based proposals) ---
        if len(items) < limit:
            remaining = limit - len(items)
            q_qs = QuotingProposal.objects.select_related("quote", "quote__client", "quote__project").order_by(
                "-updated_at"
            )[:remaining * 3]  # fetch extra to account for filtering

            for qp in q_qs:
                if len(items) >= limit:
                    break
                quote = qp.quote
                client = quote.client

                # Apply filters
                if status and qp.status not in status:
                    continue
                if client_id and client and client.id != client_id:
                    continue

                items.append(
                    {
                        "id": qp.id,
                        "title": quote.title or f"Proposal {qp.id}",
                        "proposal_type": None,
                        "status": qp.status,
                        "client_id": getattr(client, "id", None),
                        "client_name": getattr(client, "name", "") if client else None,
                        "client_email": qp.client_email,
                        "project_id": quote.project_id if quote.project else None,
                        "project_code": quote.project.code if quote.project else None,
                        "est_price": float(quote.total) if quote.total else None,
                        "est_delivery_date": str(quote.expiry_date) if quote.expiry_date else None,
                        "latest_version_number": None,
                        "qwilr_published_url": "",
                        "updated_at": str(qp.updated_at.date()) if qp.updated_at else None,
                        "source": "quoting",
                    }
                )

        return {
            "count": len(items),
            "filters": {
                "status": status,
                "client_id": client_id,
                "proposal_type": proposal_type,
            },
            "proposals": items,
        }


# =============================================================================
# GET PROPOSAL DOCUMENT CONTENT (markdown, for copy-paste while Qwilr's offline)
# =============================================================================


class GetProposalDocumentContentInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal")
    version_number: Optional[int] = Field(
        default=None,
        description="Specific version number; defaults to the latest version.",
    )


class GetProposalDocumentContentTool(BaseTool):
    """Render the proposal as a single markdown document.

    Use this when Qwilr isn't ready — the output is paste-ready for any
    doc/email client. Format switches on `proposal_type` (merchandise vs
    design/dev). Read-only.
    """

    name: str = "get_proposal_document_content"
    description: str = (
        "Render a proposal as a markdown document (title, intro, opportunity, approach, "
        "objectives, phases/line items with pricing, timeline, fee schedule, terms). "
        "Read-only. Use while Qwilr is unavailable — output is paste-ready."
    )
    args_schema: Type[BaseModel] = GetProposalDocumentContentInput

    def _run(
        self, proposal_id: int, version_number: Optional[int] = None
    ) -> Dict[str, Any]:
        return self._render_sync(proposal_id, version_number)

    async def _arun(
        self, proposal_id: int, version_number: Optional[int] = None
    ) -> Dict[str, Any]:
        return await sync_to_async(self._render_sync)(proposal_id, version_number)

    def _render_sync(
        self, proposal_id: int, version_number: Optional[int]
    ) -> Dict[str, Any]:
        from project.constants import OpportunityTypeChoices
        from project.models import ProjectProposal, ProposalVersion

        try:
            proposal = ProjectProposal.objects.select_related("client", "project").get(
                id=proposal_id
            )
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}
        if (denied := _proposal_access_denied(proposal)):
            return denied

        if version_number is not None:
            version = (
                ProposalVersion.objects.filter(
                    proposal=proposal, version_number=version_number
                ).first()
            )
        else:
            version = proposal.versions.order_by("-version_number").first()

        if version is None:
            return {
                "error": f"Proposal {proposal_id} has no versions yet — "
                "call create_proposal_version first."
            }

        is_merch = proposal.proposal_type == OpportunityTypeChoices.MERCHANDISE
        markdown = (
            _render_merchandise_markdown(proposal, version)
            if is_merch
            else _render_design_dev_markdown(proposal, version)
        )

        return {
            "proposal_id": proposal.id,
            "version_number": version.version_number,
            "proposal_type": proposal.proposal_type,
            "markdown": markdown,
        }


def _fmt_money(value) -> str:
    """Light currency formatter for the markdown renderer."""
    if value in (None, "", 0, "0", "0.00"):
        return "$0"
    try:
        from decimal import Decimal
        dec = Decimal(str(value))
    except Exception:
        return str(value)
    if dec == dec.to_integral_value():
        return f"${int(dec):,}"
    return f"${dec:,.3f}"


def _render_design_dev_markdown(proposal, version) -> str:
    client = proposal.effective_client
    client_name = getattr(client, "name", "") if client else ""
    parts: List[str] = []
    title = proposal.title or version.proposal_title or f"Proposal {proposal.pk}"
    parts.append(f"# {title}")
    if client_name:
        parts.append(f"**Prepared for:** {client_name}")
    parts.append(f"**Version:** {version.version_number}  \n**Status:** {proposal.status}")

    if version.intro_letter:
        parts.append("\n---\n")
        parts.append(version.intro_letter.strip())

    if version.opportunity_summary:
        parts.append("\n## The Opportunity\n")
        parts.append(version.opportunity_summary.strip())

    if version.approach:
        parts.append("\n## The Approach\n")
        parts.append(version.approach.strip())

    if version.objectives:
        parts.append("\n### Objectives\n")
        for obj in version.objectives:
            if obj:
                parts.append(f"- {obj}")

    if version.phases:
        parts.append("\n## Scope of Work\n")
        for i, phase in enumerate(version.phases, start=1):
            if not isinstance(phase, dict):
                continue
            parts.append(f"### Phase {i}: {phase.get('name', 'Phase')}\n")
            if phase.get("description"):
                parts.append(phase["description"].strip())
            includes = phase.get("includes") or []
            if includes:
                parts.append("\n**Includes:**")
                for it in includes:
                    parts.append(f"- {it}")
            if phase.get("deliverable"):
                parts.append(f"\n**Deliverable:** {phase['deliverable']}")
            if phase.get("fee") not in (None, "", "0"):
                parts.append(f"\n**Fee:** {_fmt_money(phase.get('fee'))}")
            parts.append("")

    if version.timeline_summary or version.timeline_weeks:
        parts.append("\n## Timeline\n")
        if version.timeline_summary:
            parts.append(version.timeline_summary.strip())
        if version.timeline_weeks:
            parts.append(f"\n**Estimated duration:** {version.timeline_weeks} weeks")
        if version.revision_rounds:
            parts.append(f"\n**Revision rounds:** {version.revision_rounds}")

    if version.est_price or version.fee_schedule:
        parts.append("\n## Investment\n")
        if version.est_price:
            parts.append(f"**Total Investment:** {_fmt_money(version.est_price)}")
        if version.fee_schedule:
            parts.append("\n**Fee Schedule:**")
            for m in version.fee_schedule:
                if isinstance(m, dict):
                    parts.append(
                        f"- **{m.get('percent', '')}%** — {m.get('milestone', '')} "
                        f"({_fmt_money(m.get('amount'))})"
                    )
        if version.hourly_rate:
            parts.append(
                f"\n**Out-of-scope hourly rate:** {_fmt_money(version.hourly_rate)}/hr"
            )

    if version.terms:
        parts.append("\n## Terms\n")
        parts.append(version.terms.strip())

    return "\n".join(parts).strip()


def _render_merchandise_markdown(proposal, version) -> str:
    client = proposal.effective_client
    client_name = getattr(client, "name", "") if client else ""
    parts: List[str] = []
    title = proposal.title or version.proposal_title or f"Proposal {proposal.pk}"
    parts.append(f"# {title}")
    if client_name:
        parts.append(f"**Prepared for:** {client_name}")
    parts.append(f"**Version:** {version.version_number}  \n**Status:** {proposal.status}")

    if version.intro_letter:
        parts.append("\n---\n")
        parts.append(version.intro_letter.strip())

    if version.scope_notes or version.opportunity_summary:
        parts.append("\n## What We're Building\n")
        parts.append((version.scope_notes or version.opportunity_summary).strip())

    payload = version.line_items
    if isinstance(payload, dict):
        line_items = payload.get("line_items") or []
        totals = payload
    else:
        line_items = payload if isinstance(payload, list) else []
        totals = {}

    if line_items:
        parts.append("\n## Pricing\n")
        parts.append("| Product | Quantity | Unit Price | Line Total |")
        parts.append("|---|---:|---:|---:|")
        for line in line_items:
            if not isinstance(line, dict):
                continue
            parts.append(
                f"| {line.get('product') or line.get('category') or ''} "
                f"| {line.get('quantity', '')} "
                f"| {_fmt_money(line.get('unit_price'))} "
                f"| {_fmt_money(line.get('line_total'))} |"
            )
        parts.append("")
        if totals.get("subtotal"):
            parts.append(f"**Subtotal:** {_fmt_money(totals['subtotal'])}")
        if totals.get("shipping") and totals["shipping"] not in ("0", "0.00"):
            parts.append(f"**Shipping:** {_fmt_money(totals['shipping'])}")
        if totals.get("labor") and totals["labor"] not in ("0", "0.00"):
            parts.append(f"**Labor:** {_fmt_money(totals['labor'])}")
        for fee in (totals.get("one_time_fees") or []):
            if isinstance(fee, dict):
                parts.append(
                    f"**{fee.get('name', 'One-time fee')}:** "
                    f"{_fmt_money(fee.get('amount'))}"
                )
        total_value = totals.get("total") or version.est_price
        if total_value:
            parts.append(f"\n**Total:** {_fmt_money(total_value)}")
    elif version.est_price:
        parts.append(f"\n## Pricing\n\n**Total:** {_fmt_money(version.est_price)}")

    delivery = version.est_delivery_date or proposal.est_delivery_date
    if delivery:
        parts.append(f"\n## Timeline\n\n**Delivery by:** {delivery}")

    if version.terms:
        parts.append("\n## Terms\n")
        parts.append(version.terms.strip())

    return "\n".join(parts).strip()
