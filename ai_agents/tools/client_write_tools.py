"""
Client-portal write tools — actions a CLIENT user can take on their own data.

All tools here:
- Are HITL-gated (in TOOLS_REQUIRE_APPROVAL)
- Use client_owns() to verify the caller owns the object
- Use require_capability() where a specific permission is needed

Tools:
    ClientApproveQuoteTool    (client_approve_quote)
    ClientApproveProposalTool (client_approve_proposal)
    RequestRevisionTool       (request_revision)
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Type

from django.db import transaction
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.tools._scope import client_owns, get_acting_user, require_capability
from notification.models import Notification
from notification.constants import NotificationTypeChoices
from project.models import Project, ProjectStatusTracking
from project.constants import ProjectStatusChoices, ProjectProposalStatusChoices
from quoting.models import Quote, QuoteStatusChoices
from user.constants import UserRoleChoices
from user.models import User


# ---------------------------------------------------------------------------
# ClientApproveQuoteTool
# ---------------------------------------------------------------------------

class ClientApproveQuoteInput(BaseModel):
    quote_id: int = Field(description="ID of the quote to approve")
    notes: Optional[str] = Field(default=None, description="Optional approval notes from client")


class ClientApproveQuoteTool(BaseTool):
    name: str = "client_approve_quote"
    description: str = """
    Approve a quote that LFB sent to the client.

    Use this when the client says:
    - "I approve the quote"
    - "Looks good, please proceed"
    - "I accept quote Q001"

    Only quotes in SENT or REVISION_REQUESTED status can be approved this way.
    Requires HITL confirmation before executing.
    """
    args_schema: Type[BaseModel] = ClientApproveQuoteInput

    def _run(self, quote_id: int, notes: Optional[str] = None) -> Dict[str, Any]:
        user = get_acting_user()

        denied = require_capability("approve_quote", user=user)
        if denied:
            return denied

        try:
            quote = Quote.objects.select_related("client").get(pk=quote_id)
        except Quote.DoesNotExist:
            return {"error": f"Quote {quote_id} not found"}

        if error := client_owns(quote, client_path="client", user=user):
            return {"error": error}

        approvable = {QuoteStatusChoices.SENT, QuoteStatusChoices.REVISION_REQUESTED}
        if quote.status not in approvable:
            return {
                "error": f"Quote is in '{quote.status}' status — only SENT or REVISION_REQUESTED quotes can be approved."
            }

        quote.status = QuoteStatusChoices.APPROVED
        quote.save()

        self._notify_staff(quote, notes)

        return {
            "success": True,
            "quote_id": quote.id,
            "quote_code": quote.code,
            "new_status": quote.status,
            "notes": notes or "",
        }

    def _notify_staff(self, quote, notes):
        try:
            staff = User.objects.filter(
                role__in=[UserRoleChoices.ADMIN, UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER],
                is_active=True,
            )
            Notification.add_notification(
                title=f"Quote {quote.code} approved by client",
                message=f"Client approved quote {quote.code}." + (f" Notes: {notes}" if notes else ""),
                notification_type=NotificationTypeChoices.GENERAL,
                content_object=quote,
                recipients=staff,
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# ClientApproveProposalTool
# ---------------------------------------------------------------------------

class ClientApproveProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to approve")
    notes: Optional[str] = Field(default=None, description="Optional approval notes from client")


class ClientApproveProposalTool(BaseTool):
    name: str = "client_approve_proposal"
    description: str = """
    Approve a project proposal that LFB sent to the client.

    Use this when the client says:
    - "I approve the proposal"
    - "Let's move forward with the proposal"
    - "I accept proposal P001"

    Only proposals in SENT, PENDING, or RE_SENT status can be approved.
    Requires HITL confirmation before executing.
    """
    args_schema: Type[BaseModel] = ClientApproveProposalInput

    def _run(self, proposal_id: int, notes: Optional[str] = None) -> Dict[str, Any]:
        from project.models import ProjectProposal

        user = get_acting_user()

        denied = require_capability("approve_proposals", user=user)
        if denied:
            return denied

        try:
            proposal = ProjectProposal.objects.select_related("client").get(pk=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        if error := client_owns(proposal, client_path="client", user=user):
            return {"error": error}

        approvable = {
            ProjectProposalStatusChoices.SENT,
            ProjectProposalStatusChoices.PENDING,
            ProjectProposalStatusChoices.RE_SENT,
        }
        if proposal.status not in approvable:
            return {
                "error": f"Proposal is in '{proposal.status}' status — cannot approve from this state."
            }

        proposal.status = ProjectProposalStatusChoices.APPROVED
        proposal.save()

        self._notify_staff(proposal, notes)

        return {
            "success": True,
            "proposal_id": proposal.id,
            "new_status": proposal.status,
            "notes": notes or "",
        }

    def _notify_staff(self, proposal, notes):
        try:
            staff = User.objects.filter(
                role__in=[UserRoleChoices.ADMIN, UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER],
                is_active=True,
            )
            Notification.add_notification(
                title=f"Proposal approved by client",
                message=f"Client approved proposal #{proposal.id}." + (f" Notes: {notes}" if notes else ""),
                notification_type=NotificationTypeChoices.GENERAL,
                content_object=proposal,
                recipients=staff,
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# RequestRevisionTool
# ---------------------------------------------------------------------------

class RequestRevisionInput(BaseModel):
    project_id: int = Field(description="ID of the project to request revision on")
    revision_notes: str = Field(
        description="Detailed description of what changes the client is requesting"
    )


class RequestRevisionTool(BaseTool):
    name: str = "request_revision"
    description: str = """
    Submit a revision request on a project currently under review.

    Use this when the client says:
    - "I need changes on this project"
    - "Can you revise the design?"
    - "I have feedback on project X"
    - "Please make the following changes: ..."

    The project must be in REVIEW or APPROVED status to request revision.
    Requires HITL confirmation so the client can review their notes before submitting.
    """
    args_schema: Type[BaseModel] = RequestRevisionInput

    def _run(self, project_id: int, revision_notes: str) -> Dict[str, Any]:
        user = get_acting_user()

        try:
            project = Project.objects.select_related("client").get(pk=project_id)
        except Project.DoesNotExist:
            return {"error": f"Project {project_id} not found"}

        if error := client_owns(project, client_path="client", user=user):
            return {"error": error}

        revisable = {ProjectStatusChoices.REVIEW, ProjectStatusChoices.APPROVED}
        if project.status not in revisable:
            return {
                "error": (
                    f"Project is in '{project.status}' status — "
                    "revision requests can only be made when the project is in REVIEW or APPROVED status."
                )
            }

        old_status = project.status
        with transaction.atomic():
            project.status = ProjectStatusChoices.REVISION
            project.save()

            ProjectStatusTracking.objects.create(
                project=project,
                old_status=old_status,
                new_status=ProjectStatusChoices.REVISION,
                comment=f"Revision requested by client: {revision_notes}",
            )

        self._notify_staff(project, revision_notes)

        return {
            "success": True,
            "project_id": project.id,
            "project_code": project.code,
            "new_status": project.status,
            "revision_notes": revision_notes,
        }

    def _notify_staff(self, project, notes):
        try:
            staff = User.objects.filter(
                role__in=[UserRoleChoices.ADMIN, UserRoleChoices.OWNER, UserRoleChoices.PROJECT_MANAGER],
                is_active=True,
            )
            Notification.add_notification(
                title=f"Revision requested on {project.code}",
                message=f"Client requested revision on project {project.code}: {notes}",
                notification_type=NotificationTypeChoices.GENERAL,
                content_object=project,
                recipients=staff,
            )
        except Exception:
            pass

