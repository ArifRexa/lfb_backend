"""
Proposal follow-up helpers (Phase E7 — aging).

Two tools:
- `draft_proposal_followup` (read-only) — composes a short bump email the
  user can review/edit/send. No Gmail send path exists yet, so the user
  copies the output into their mail client (or we wire send later).
- `mark_proposal_followed_up` (HITL) — bumps `follow_up_count`, stamps
  `last_followup_at`, auto-resolves aging badges since the clock resets,
  and flags "consider archiving" after 3 follow-ups with no response.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


_ARCHIVE_SUGGEST_AT = 3  # follow-up count after which we suggest archiving


# =============================================================================
# DRAFT PROPOSAL FOLLOW-UP (read-only)
# =============================================================================


class DraftProposalFollowupInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal to bump")
    tone: str = Field(
        default="casual",
        description="Tone: 'casual' (short, conversational — default), "
        "'polite' (more formal), or 'urgent' (direct, deadline-focused).",
    )


class DraftProposalFollowupTool(BaseTool):
    """Compose a draft follow-up email for an open proposal. Read-only.

    Returns subject + body the user can review and edit. Uses the proposal's
    Qwilr URL (if present) or the markdown document URL placeholder. Does
    not send; no Gmail send path is wired up yet.
    """

    name: str = "draft_proposal_followup"
    description: str = (
        "Draft a short follow-up email for an open proposal (one-line bump). "
        "Returns subject + body text + recipient email. Read-only — user copies and sends."
    )
    args_schema: Type[BaseModel] = DraftProposalFollowupInput

    def _run(self, proposal_id: int, tone: str = "casual") -> Dict[str, Any]:
        return self._draft_sync(proposal_id, tone)

    async def _arun(self, proposal_id: int, tone: str = "casual") -> Dict[str, Any]:
        return await sync_to_async(self._draft_sync)(proposal_id, tone)

    def _draft_sync(self, proposal_id: int, tone: str) -> Dict[str, Any]:
        from project.models import ProjectProposal

        try:
            proposal = ProjectProposal.objects.select_related("client", "project").get(
                id=proposal_id
            )
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        client = proposal.effective_client
        if client is None:
            return {"error": f"Proposal {proposal_id} has no client on file"}

        client_first = (
            (getattr(client, "name", "") or "").split(" ", 1)[0] if client else ""
        )
        recipient = getattr(client, "email", "") or ""
        title = proposal.title or "the proposal"
        proposal_url = (
            proposal.qwilr_published_url or proposal.url or ""
        )

        subject = f"Re: {title}"
        link_line = f"\n\n{proposal_url}" if proposal_url else ""

        if tone == "polite":
            body = (
                f"Hi {client_first or 'there'},\n\n"
                f"Just wanted to follow up on {title}. "
                f"Please let me know if you have any questions or if there's anything you'd like adjusted — happy to jump on a quick call at your convenience."
                f"{link_line}"
            )
        elif tone == "urgent":
            body = (
                f"Hi {client_first or 'there'},\n\n"
                f"Circling back on {title} — we need to lock timing soon to hit the delivery date. "
                f"Can you confirm or flag anything that needs to change this week?"
                f"{link_line}"
            )
        else:  # casual (default)
            body = (
                f"Hey {client_first or 'there'} — just bumping {title} back up. "
                f"Let me know if you have any questions or if anything needs adjusting. "
                f"Happy to hop on a quick call."
                f"{link_line}"
            )

        return {
            "proposal_id": proposal.pk,
            "subject": subject,
            "body": body,
            "to": recipient,
            "tone": tone,
            "follow_up_count_so_far": proposal.follow_up_count,
            "proposal_url": proposal_url,
            "note": (
                "Follow-up #3 — consider archiving instead of bumping again."
                if proposal.follow_up_count >= _ARCHIVE_SUGGEST_AT
                else None
            ),
        }


# =============================================================================
# MARK PROPOSAL FOLLOWED UP (HITL — write)
# =============================================================================


class MarkProposalFollowedUpInput(BaseModel):
    proposal_id: int = Field(description="ID of the proposal")
    note: str = Field(default="", description="Optional note — what was said, channel, etc.")


class MarkProposalFollowedUpTool(BaseTool):
    """Record that a follow-up was sent — bumps follow_up_count, stamps
    last_followup_at, auto-resolves aging badges (the clock resets). HITL required.
    """

    name: str = "mark_proposal_followed_up"
    description: str = (
        "Record that you sent a follow-up on this proposal. Bumps the "
        "follow-up counter, resets the aging clock, and auto-resolves any "
        "open aging badges (7/14/21-day). HITL required."
    )
    args_schema: Type[BaseModel] = MarkProposalFollowedUpInput

    def _run(self, proposal_id: int, note: str = "") -> Dict[str, Any]:
        return self._mark_sync(proposal_id, note)

    async def _arun(self, proposal_id: int, note: str = "") -> Dict[str, Any]:
        return await sync_to_async(self._mark_sync)(proposal_id, note)

    def _mark_sync(self, proposal_id: int, note: str) -> Dict[str, Any]:
        from django.utils import timezone
        from project.models import ProjectProposal
        from ai_agents.services.badge_rules import BadgeRulesEngine

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        proposal.follow_up_count = (proposal.follow_up_count or 0) + 1
        proposal.last_followup_at = timezone.now()
        proposal.save(update_fields=["follow_up_count", "last_followup_at"])

        # Re-evaluate aging rules — last_followup_at resets the clock so open
        # badges should auto-resolve.
        created, resolved = BadgeRulesEngine().evaluate_object(proposal)

        suggest_archive = proposal.follow_up_count >= _ARCHIVE_SUGGEST_AT

        return {
            "success": True,
            "proposal_id": proposal.pk,
            "follow_up_count": proposal.follow_up_count,
            "last_followup_at": proposal.last_followup_at.isoformat(),
            "badges_auto_resolved": len(resolved),
            "badges_created": len(created),
            "suggest_archive": suggest_archive,
            "message": (
                f"Logged follow-up #{proposal.follow_up_count}. "
                + (
                    "Three follow-ups with no response — consider archiving instead of sending another."
                    if suggest_archive
                    else "Aging clock reset."
                )
            ),
            "note": note,
        }
