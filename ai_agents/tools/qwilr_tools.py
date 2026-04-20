"""
Qwilr push / re-push tools for the ProposalAgent.

Flow:
  1. `push_proposal_to_qwilr` (HITL) — first push. Creates a Qwilr page from
     the configured template, saves `qwilr_page_id` + `qwilr_published_url`
     on the ProjectProposal, bumps `qwilr_version`, and transitions status
     READY → SENT via the proposal state machine.
  2. `repush_proposal_to_qwilr` (HITL) — subsequent pushes. Updates the
     existing page in place (same URL), bumps `qwilr_version`, and
     transitions REVISED → RE_SENT.
  3. `get_qwilr_page_info` (read-only) — checks current state / published URL
     of a Qwilr page.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


# =============================================================================
# PUSH PROPOSAL TO QWILR (first-time push)
# =============================================================================


class PushProposalToQwilrInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to push")
    template_id: Optional[str] = Field(
        default=None,
        description="Qwilr template id (optional — defaults to the configured "
        "template for the proposal's type).",
    )
    tags: Optional[list[str]] = Field(
        default=None, description="Optional Qwilr tags applied to the created page"
    )


class PushProposalToQwilrTool(BaseTool):
    """Create a Qwilr page for a READY proposal and mark it SENT. HITL required."""

    name: str = "push_proposal_to_qwilr"
    description: str = (
        "Create a Qwilr page for a proposal and send it. "
        "Requires status=READY. Uses the Qwilr template configured for the proposal's type "
        "(override via template_id). On success: saves qwilr_page_id + qwilr_published_url, "
        "bumps qwilr_version to 1, transitions status READY→SENT."
    )
    args_schema: Type[BaseModel] = PushProposalToQwilrInput

    def _run(
        self,
        proposal_id: int,
        template_id: Optional[str] = None,
        tags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        return self._push_sync(proposal_id, template_id, tags)

    async def _arun(
        self,
        proposal_id: int,
        template_id: Optional[str] = None,
        tags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._push_sync)(proposal_id, template_id, tags)

    def _push_sync(
        self,
        proposal_id: int,
        template_id: Optional[str],
        tags: Optional[list[str]],
    ) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from project.constants import ProjectProposalStatusChoices as S
        from project.services.proposal_state_machine import (
            advance,
            IllegalTransitionError,
        )
        from integration.services.qwilr_service import QwilrService, QwilrAPIError
        from integration.services.qwilr_mappers import (
            proposal_version_to_substitutions,
        )

        if not QwilrService.is_configured():
            return {
                "error": "Qwilr is not configured. Set QWILR_API_TOKEN in settings.",
            }

        try:
            proposal = ProjectProposal.objects.select_related("client").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        version = proposal.latest_version
        if version is None:
            return {
                "error": f"Proposal {proposal_id} has no version to push. "
                "Call create_proposal_version first."
            }

        resolved_template_id = template_id or QwilrService.resolve_template_id(
            proposal.proposal_type
        )
        if not resolved_template_id:
            return {
                "error": "No Qwilr template configured. Pass template_id or set "
                "QWILR_DEFAULT_TEMPLATE_ID / QWILR_TEMPLATE_MERCHANDISE_ID / "
                "QWILR_TEMPLATE_DESIGN_DEV_ID."
            }

        substitutions = proposal_version_to_substitutions(version, proposal)
        try:
            response = QwilrService.create_page_from_template(
                template_id=resolved_template_id,
                name=proposal.title or f"Proposal {proposal.pk}",
                substitutions=substitutions,
                tags=tags or [f"proposal-{proposal.pk}"],
                metadata={
                    "proposal_id": str(proposal.pk),
                    "proposal_version": str(version.version_number),
                    "proposal_type": str(proposal.proposal_type),
                },
            )
        except QwilrAPIError as exc:
            return {
                "error": f"Qwilr push failed: {exc}",
                "status_code": exc.status_code,
                "response": exc.response_body,
            }

        page_id = QwilrService.extract_page_id(response)
        share_url = QwilrService.extract_share_url(response)

        proposal.qwilr_page_id = page_id
        proposal.qwilr_template_id = resolved_template_id
        proposal.qwilr_published_url = share_url
        proposal.qwilr_version = 1
        if share_url and not proposal.url:
            # Legacy `url` field — populate it the first time for back-compat.
            proposal.url = share_url
        proposal.save(
            update_fields=[
                "qwilr_page_id",
                "qwilr_template_id",
                "qwilr_published_url",
                "qwilr_version",
                "url",
            ]
        )

        transition_error = None
        try:
            advance(proposal, S.SENT, reason="Qwilr page created")
        except IllegalTransitionError as e:
            transition_error = str(e)

        return {
            "success": True,
            "proposal_id": proposal.pk,
            "qwilr_page_id": page_id,
            "qwilr_published_url": share_url,
            "qwilr_version": proposal.qwilr_version,
            "new_status": proposal.status,
            "transition_warning": transition_error,
            "message": (
                f"Pushed to Qwilr. Proposal {proposal.pk} → {share_url or '(no url)'}"
            ),
        }


# =============================================================================
# RE-PUSH PROPOSAL TO QWILR (updates existing page)
# =============================================================================


class RePushProposalToQwilrInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to update")


class RePushProposalToQwilrTool(BaseTool):
    """Update an existing Qwilr page with the latest version. HITL required."""

    name: str = "repush_proposal_to_qwilr"
    description: str = (
        "Update an existing Qwilr page with the proposal's latest version. "
        "Requires a prior push (qwilr_page_id must be set). Bumps qwilr_version "
        "and transitions status REVISED → RE_SENT (or stays current if the "
        "proposal hasn't been formally revised)."
    )
    args_schema: Type[BaseModel] = RePushProposalToQwilrInput

    def _run(self, proposal_id: int) -> Dict[str, Any]:
        return self._repush_sync(proposal_id)

    async def _arun(self, proposal_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._repush_sync)(proposal_id)

    def _repush_sync(self, proposal_id: int) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from project.constants import ProjectProposalStatusChoices as S
        from project.services.proposal_state_machine import (
            advance,
            can_transition,
            IllegalTransitionError,
        )
        from integration.services.qwilr_service import QwilrService, QwilrAPIError
        from integration.services.qwilr_mappers import (
            proposal_version_to_substitutions,
        )

        if not QwilrService.is_configured():
            return {
                "error": "Qwilr is not configured. Set QWILR_API_TOKEN in settings."
            }

        try:
            proposal = ProjectProposal.objects.select_related("client").get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        if not proposal.qwilr_page_id:
            return {
                "error": f"Proposal {proposal_id} has no Qwilr page yet. "
                "Use push_proposal_to_qwilr for the first push."
            }

        version = proposal.latest_version
        if version is None:
            return {"error": f"Proposal {proposal_id} has no version to push."}

        substitutions = proposal_version_to_substitutions(version, proposal)
        try:
            response = QwilrService.update_page(
                page_id=proposal.qwilr_page_id,
                substitutions=substitutions,
            )
        except QwilrAPIError as exc:
            return {
                "error": f"Qwilr update failed: {exc}",
                "status_code": exc.status_code,
                "response": exc.response_body,
            }

        new_url = QwilrService.extract_share_url(response) or proposal.qwilr_published_url
        proposal.qwilr_published_url = new_url
        proposal.qwilr_version = (proposal.qwilr_version or 0) + 1
        proposal.save(update_fields=["qwilr_published_url", "qwilr_version"])

        transition_warning = None
        if can_transition(proposal.status, S.RE_SENT):
            try:
                advance(proposal, S.RE_SENT, reason="Qwilr page re-pushed")
            except IllegalTransitionError as e:
                transition_warning = str(e)

        return {
            "success": True,
            "proposal_id": proposal.pk,
            "qwilr_page_id": proposal.qwilr_page_id,
            "qwilr_published_url": new_url,
            "qwilr_version": proposal.qwilr_version,
            "new_status": proposal.status,
            "transition_warning": transition_warning,
            "message": f"Qwilr page updated. Version now v{proposal.qwilr_version}.",
        }


# =============================================================================
# GET QWILR PAGE INFO (read-only)
# =============================================================================


class GetQwilrPageInfoInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal")


class GetQwilrPageInfoTool(BaseTool):
    """Read the current Qwilr page state for a proposal. Read-only."""

    name: str = "get_qwilr_page_info"
    description: str = (
        "Read the current Qwilr page state for a proposal — published URL, "
        "version, metadata, acceptance/view events (if Qwilr returns them). Read-only."
    )
    args_schema: Type[BaseModel] = GetQwilrPageInfoInput

    def _run(self, proposal_id: int) -> Dict[str, Any]:
        return self._get_sync(proposal_id)

    async def _arun(self, proposal_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(proposal_id)

    def _get_sync(self, proposal_id: int) -> Dict[str, Any]:
        from project.models import ProjectProposal
        from integration.services.qwilr_service import QwilrService, QwilrAPIError

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        if not proposal.qwilr_page_id:
            return {
                "proposal_id": proposal.pk,
                "qwilr_page_id": "",
                "qwilr_published_url": "",
                "message": "No Qwilr page has been pushed for this proposal yet.",
            }

        if not QwilrService.is_configured():
            return {
                "proposal_id": proposal.pk,
                "qwilr_page_id": proposal.qwilr_page_id,
                "qwilr_published_url": proposal.qwilr_published_url,
                "qwilr_version": proposal.qwilr_version,
                "warning": "QWILR_API_TOKEN not configured; returning cached fields only.",
            }

        try:
            response = QwilrService.get_page(
                proposal.qwilr_page_id, expand=["metadata", "acceptance"]
            )
        except QwilrAPIError as exc:
            return {
                "error": f"Qwilr get failed: {exc}",
                "status_code": exc.status_code,
                "response": exc.response_body,
            }

        return {
            "proposal_id": proposal.pk,
            "qwilr_page_id": proposal.qwilr_page_id,
            "qwilr_published_url": QwilrService.extract_share_url(response)
            or proposal.qwilr_published_url,
            "qwilr_version": proposal.qwilr_version,
            "qwilr_raw": response,
        }
