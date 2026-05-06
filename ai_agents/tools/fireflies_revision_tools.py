"""
Revision auto-detect tools (Phase E4).

Given an open proposal, surface Fireflies transcripts that landed AFTER the
last client-facing send (sent_at / re_sent_at / last_followup_at) and match
the proposal's client. The agent then reads the transcript + current version
and proposes a structured diff to the user, who HITL-approves the
`create_proposal_version` call.

The diff extraction itself is done by the LLM from the transcript text — no
separate extraction service — so this module is intentionally thin.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


class FindRecentTranscriptsForProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the open proposal")
    days: int = Field(
        default=30,
        description="Max look-back window in days; ignored if the proposal "
        "has a last-send/follow-up timestamp within that window.",
    )
    include_no_match: bool = Field(
        default=False,
        description="Include transcripts with no client match (tier 3)",
    )


class FindRecentTranscriptsForProposalTool(BaseTool):
    """Surface Fireflies transcripts for an open proposal that landed since
    the last send / follow-up. Used to drive the revision-cycle flow:

    user: 'any updates on P-042?'
      → agent: find_recent_transcripts_for_proposal(proposal_id=42)
      → agent: get_fireflies_transcript_text(...)   # reads the new call
      → agent: get_proposal_details(proposal_id=42) # current version
      → agent: proposes structured diff to user
      → user approves → agent: create_proposal_version(...) [HITL]

    Read-only.
    """

    name: str = "find_recent_transcripts_for_proposal"
    description: str = (
        "Find Fireflies transcripts that landed AFTER the proposal's last send / "
        "re-send / follow-up and match its client. Use when the user asks about "
        "updates on an open proposal or when confirming a revision source. Read-only."
    )
    args_schema: Type[BaseModel] = FindRecentTranscriptsForProposalInput

    def _run(
        self, proposal_id: int, days: int = 30, include_no_match: bool = False
    ) -> Dict[str, Any]:
        return self._find_sync(proposal_id, days, include_no_match)

    async def _arun(
        self, proposal_id: int, days: int = 30, include_no_match: bool = False
    ) -> Dict[str, Any]:
        return await sync_to_async(self._find_sync)(
            proposal_id, days, include_no_match
        )

    def _find_sync(
        self, proposal_id: int, days: int, include_no_match: bool
    ) -> Dict[str, Any]:
        from django.utils import timezone

        from integration.models.fireflies import FirefliesMeeting
        from integration.services.fireflies_matching import (
            MatchTier,
            classify_meeting,
        )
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

        # Cutoff: later of (last client-facing event, look-back window start).
        cutoff_candidates = [
            proposal.last_followup_at,
            proposal.re_sent_at,
            proposal.sent_at,
        ]
        last_touch = next((t for t in cutoff_candidates if t is not None), None)
        window_start = timezone.now() - timedelta(days=max(1, days))
        cutoff = last_touch or window_start
        if last_touch is not None and last_touch < window_start:
            cutoff = window_start

        # Already-linked meetings — surfaced but flagged so the agent doesn't
        # double-process.
        linked_ids = set(
            proposal.fireflies_meetings.values_list("id", flat=True)
        )

        recent_qs = (
            FirefliesMeeting.objects.filter(meeting_date__gte=cutoff)
            .order_by("-meeting_date")[:100]
        )

        grouped: Dict[str, List[Dict[str, Any]]] = {
            "high_confidence": [],
            "possible": [],
            "no_match": [],
        }

        for meeting in recent_qs:
            match = classify_meeting(meeting, client)
            if match.tier == MatchTier.NO_MATCH and not include_no_match:
                continue
            item = match.to_dict()
            item["already_linked"] = meeting.pk in linked_ids
            bucket = (
                "high_confidence"
                if match.tier == MatchTier.HIGH
                else "possible"
                if match.tier == MatchTier.POSSIBLE
                else "no_match"
            )
            grouped[bucket].append(item)

        return {
            "proposal_id": proposal.pk,
            "proposal_status": proposal.status,
            "cutoff_used": cutoff.isoformat() if cutoff else None,
            "client_id": getattr(client, "id", None),
            "client_name": getattr(client, "name", "") or "",
            "total": sum(len(v) for v in grouped.values()),
            **grouped,
            "note": (
                "`already_linked=True` means the transcript is already attached "
                "to this proposal — treat as a reference, not a new source."
            ),
        }
