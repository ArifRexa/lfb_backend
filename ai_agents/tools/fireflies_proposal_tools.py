"""
Fireflies tools for the proposal flow.

Reuses the existing `integration.services.fireflies_service.FirefliesService`
(GraphQL fetch) + `FirefliesMeeting` model; adds a thin matching layer for
client-↔-meeting classification and HITL-gated linkage to a `ProjectProposal`.

Tools:
- `list_fireflies_transcripts_for_client` — tiered (HIGH / POSSIBLE) list.
- `list_unmatched_fireflies_transcripts` — Tier 3 "no match" transcripts for
  the 'check the third one' flow.
- `get_fireflies_transcript_text` — fetch the full transcript text so the LLM
  can read scope, quantities, delivery dates, gaps, etc.
- `link_fireflies_transcript_to_proposal` — HITL; attaches a FirefliesMeeting
  to a ProjectProposal (M2M).
- `refresh_fireflies_meetings` — pull a specific meeting from the Fireflies
  GraphQL API if it isn't in our DB yet (useful after user retitles).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


# =============================================================================
# LIST FIREFLIES TRANSCRIPTS FOR CLIENT (tiered)
# =============================================================================


class ListFirefliesTranscriptsForClientInput(BaseModel):
    client_id: int = Field(description="User ID of the client to match transcripts against")
    days: int = Field(default=30, description="Look-back window in days (default 30)")
    limit: int = Field(default=20, description="Max recent transcripts to classify")
    include_no_match: bool = Field(
        default=False,
        description="Include transcripts with no client match (tier 3)",
    )


class ListFirefliesTranscriptsForClientTool(BaseTool):
    """Tiered list of recent Fireflies transcripts for a specific client.
    Read-only."""

    name: str = "list_fireflies_transcripts_for_client"
    description: str = (
        "List recent Fireflies transcripts classified against a client. "
        "Returns HIGH confidence (participant match), POSSIBLE (name in transcript body), "
        "and optionally NO_MATCH. Use at the start of a 'create proposal from recorded call' flow."
    )
    args_schema: Type[BaseModel] = ListFirefliesTranscriptsForClientInput

    def _run(self, **kwargs) -> Dict[str, Any]:
        return self._list_sync(**kwargs)

    async def _arun(self, **kwargs) -> Dict[str, Any]:
        return await sync_to_async(self._list_sync)(**kwargs)

    def _list_sync(
        self,
        client_id: int,
        days: int = 30,
        limit: int = 20,
        include_no_match: bool = False,
    ) -> Dict[str, Any]:
        from integration.services.fireflies_matching import (
            match_recent_meetings_for_client,
        )
        from user.models import User

        client = User.objects.filter(id=client_id).first()
        if client is None:
            return {"error": f"Client {client_id} not found"}

        matches = match_recent_meetings_for_client(
            client,
            days=days,
            limit=limit,
            include_no_match=include_no_match,
        )

        grouped: Dict[str, List[Dict[str, Any]]] = {
            "high": [],
            "possible": [],
            "no_match": [],
        }
        for match in matches:
            grouped[match.tier.value].append(match.to_dict())

        return {
            "client_id": client_id,
            "client_name": getattr(client, "name", "") or "",
            "days": days,
            "total": sum(len(v) for v in grouped.values()),
            "high_confidence": grouped["high"],
            "possible": grouped["possible"],
            "no_match": grouped["no_match"],
        }


# =============================================================================
# LIST UNMATCHED FIREFLIES TRANSCRIPTS (for "check the third one")
# =============================================================================


class ListUnmatchedFirefliesTranscriptsInput(BaseModel):
    days: int = Field(default=30, description="Look-back window in days")
    limit: int = Field(default=20, description="Max transcripts to return")


class ListUnmatchedFirefliesTranscriptsTool(BaseTool):
    """Recent Fireflies transcripts not yet linked to any project or proposal.
    Useful when the user says 'check that third one' — transcripts with
    generic titles or unknown numbers. Read-only."""

    name: str = "list_unmatched_fireflies_transcripts"
    description: str = (
        "List recent Fireflies transcripts with no project or proposal link yet. "
        "Use this to surface generic-title meetings the user might want to inspect. Read-only."
    )
    args_schema: Type[BaseModel] = ListUnmatchedFirefliesTranscriptsInput

    def _run(self, days: int = 30, limit: int = 20) -> Dict[str, Any]:
        return self._list_sync(days, limit)

    async def _arun(self, days: int = 30, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._list_sync)(days, limit)

    def _list_sync(self, days: int, limit: int) -> Dict[str, Any]:
        from integration.services.fireflies_matching import unmatched_recent_meetings

        meetings = list(unmatched_recent_meetings(days=days, limit=limit))
        items = [
            {
                "fireflies_id": m.fireflies_id,
                "meeting_db_id": m.pk,
                "title": m.title,
                "meeting_date": m.meeting_date.isoformat() if m.meeting_date else None,
                "duration_minutes": m.duration_minutes,
                "organizer_email": m.organizer_email,
                "participants": m.participants or [],
                "summary_preview": (m.summary or "")[:300],
            }
            for m in meetings
        ]
        return {"count": len(items), "transcripts": items}


# =============================================================================
# GET FIREFLIES TRANSCRIPT TEXT (full body, for LLM scope extraction)
# =============================================================================


class GetFirefliesTranscriptTextInput(BaseModel):
    meeting_db_id: Optional[int] = Field(
        default=None, description="DB id of the FirefliesMeeting row"
    )
    fireflies_id: Optional[str] = Field(
        default=None, description="Fireflies meeting id (external)"
    )
    max_chars: int = Field(
        default=40000,
        description="Cap the returned transcript length to protect context",
    )


class GetFirefliesTranscriptTextTool(BaseTool):
    """Fetch full transcript text + summary + action items for a meeting.
    Read-only. Use this so the LLM can extract scope (products, quantities,
    delivery dates, budget signals, decoration methods) and surface gaps."""

    name: str = "get_fireflies_transcript_text"
    description: str = (
        "Get the full transcript text + summary + action items + participants "
        "for a specific Fireflies meeting (by DB id or Fireflies id). "
        "Read the content to extract proposal scope and surface gaps. Read-only."
    )
    args_schema: Type[BaseModel] = GetFirefliesTranscriptTextInput

    def _run(
        self,
        meeting_db_id: Optional[int] = None,
        fireflies_id: Optional[str] = None,
        max_chars: int = 40000,
    ) -> Dict[str, Any]:
        return self._get_sync(meeting_db_id, fireflies_id, max_chars)

    async def _arun(
        self,
        meeting_db_id: Optional[int] = None,
        fireflies_id: Optional[str] = None,
        max_chars: int = 40000,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(meeting_db_id, fireflies_id, max_chars)

    def _get_sync(
        self,
        meeting_db_id: Optional[int],
        fireflies_id: Optional[str],
        max_chars: int,
    ) -> Dict[str, Any]:
        from integration.models.fireflies import FirefliesMeeting

        if not meeting_db_id and not fireflies_id:
            return {"error": "Provide meeting_db_id or fireflies_id"}

        qs = FirefliesMeeting.objects.all()
        meeting = (
            qs.filter(pk=meeting_db_id).first()
            if meeting_db_id
            else qs.filter(fireflies_id=fireflies_id).first()
        )
        if meeting is None:
            return {"error": "FirefliesMeeting not found"}

        text = meeting.transcript_text or ""
        truncated = False
        max_chars = max(1000, min(max_chars or 40000, 200_000))
        if len(text) > max_chars:
            text = text[:max_chars]
            truncated = True

        return {
            "fireflies_id": meeting.fireflies_id,
            "meeting_db_id": meeting.pk,
            "title": meeting.title,
            "meeting_date": meeting.meeting_date.isoformat()
            if meeting.meeting_date
            else None,
            "duration_minutes": meeting.duration_minutes,
            "organizer_email": meeting.organizer_email,
            "participants": meeting.participants or [],
            "summary": meeting.summary or "",
            "action_items": meeting.action_items or [],
            "topics": meeting.topics or [],
            "transcript_text": text,
            "transcript_truncated": truncated,
        }


# =============================================================================
# LINK FIREFLIES TRANSCRIPT TO PROPOSAL (HITL — write)
# =============================================================================


class LinkFirefliesTranscriptToProposalInput(BaseModel):
    proposal_id: int = Field(description="ID of the ProjectProposal")
    meeting_db_ids: List[int] = Field(
        description="DB ids of FirefliesMeeting rows to link"
    )


class LinkFirefliesTranscriptToProposalTool(BaseTool):
    """Attach one or more Fireflies transcripts to a proposal (M2M).
    HITL required."""

    name: str = "link_fireflies_transcript_to_proposal"
    description: str = (
        "Attach Fireflies transcript(s) to a proposal as the source-of-scope record. "
        "The transcripts appear in proposal.fireflies_meetings for audit and revision diffing."
    )
    args_schema: Type[BaseModel] = LinkFirefliesTranscriptToProposalInput

    def _run(self, proposal_id: int, meeting_db_ids: List[int]) -> Dict[str, Any]:
        return self._link_sync(proposal_id, meeting_db_ids)

    async def _arun(self, proposal_id: int, meeting_db_ids: List[int]) -> Dict[str, Any]:
        return await sync_to_async(self._link_sync)(proposal_id, meeting_db_ids)

    def _link_sync(self, proposal_id: int, meeting_db_ids: List[int]) -> Dict[str, Any]:
        from integration.models.fireflies import FirefliesMeeting
        from project.models import ProjectProposal

        try:
            proposal = ProjectProposal.objects.get(id=proposal_id)
        except ProjectProposal.DoesNotExist:
            return {"error": f"Proposal {proposal_id} not found"}

        meetings = list(FirefliesMeeting.objects.filter(pk__in=meeting_db_ids))
        missing = set(meeting_db_ids) - {m.pk for m in meetings}
        if missing:
            return {"error": f"FirefliesMeeting rows not found: {sorted(missing)}"}

        proposal.fireflies_meetings.add(*meetings)
        linked = [
            {
                "meeting_db_id": m.pk,
                "fireflies_id": m.fireflies_id,
                "title": m.title,
            }
            for m in meetings
        ]
        return {
            "success": True,
            "proposal_id": proposal.pk,
            "linked": linked,
            "total_linked_now": proposal.fireflies_meetings.count(),
        }


# =============================================================================
# REFRESH FIREFLIES MEETINGS (pull specific meeting into our DB)
# =============================================================================


class RefreshFirefliesMeetingInput(BaseModel):
    fireflies_id: str = Field(description="The Fireflies external meeting id to (re)fetch")


class RefreshFirefliesMeetingTool(BaseTool):
    """Fetch a meeting from the Fireflies API and upsert our FirefliesMeeting
    row. Useful when the user retitles a transcript in Fireflies UI and asks
    the agent to refresh. Read-only externally; internally upserts one row."""

    name: str = "refresh_fireflies_meeting"
    description: str = (
        "Refetch a Fireflies meeting from the API (by fireflies_id) and update "
        "our local record. Use when the user retitled the meeting in Fireflies."
    )
    args_schema: Type[BaseModel] = RefreshFirefliesMeetingInput

    def _run(self, fireflies_id: str) -> Dict[str, Any]:
        return self._refresh_sync(fireflies_id)

    async def _arun(self, fireflies_id: str) -> Dict[str, Any]:
        return await sync_to_async(self._refresh_sync)(fireflies_id)

    def _refresh_sync(self, fireflies_id: str) -> Dict[str, Any]:
        from integration.models.fireflies import FirefliesMeeting
        from integration.services.fireflies_service import FirefliesService

        if not FirefliesService.get_api_key():
            return {
                "error": "FIREFLIES_API_KEY not configured — cannot refresh remotely. "
                "Use the existing DB row only."
            }

        raw = FirefliesService.fetch_transcript(fireflies_id)
        if not raw:
            return {"error": f"No transcript returned for {fireflies_id}"}

        parsed = FirefliesService.parse_transcript_data(raw)
        meeting, created = FirefliesMeeting.objects.update_or_create(
            fireflies_id=fireflies_id,
            defaults={
                "title": parsed.get("title") or "",
                "meeting_date": parsed.get("meeting_date"),
                "meeting_url": parsed.get("meeting_url") or "",
                "duration_minutes": parsed.get("duration_minutes") or 0,
                "transcript_text": parsed.get("transcript_text") or "",
                "transcript_json": parsed.get("transcript_json") or {},
                "summary": parsed.get("summary") or "",
                "action_items": parsed.get("action_items") or [],
                "topics": parsed.get("topics") or [],
                "participants": parsed.get("participants") or [],
                "organizer_email": parsed.get("organizer_email") or "",
                "recording_url": parsed.get("recording_url") or "",
                "event_type": "transcription_completed",
            },
        )
        return {
            "success": True,
            "created": created,
            "meeting_db_id": meeting.pk,
            "fireflies_id": meeting.fireflies_id,
            "title": meeting.title,
            "meeting_date": meeting.meeting_date.isoformat()
            if meeting.meeting_date
            else None,
        }
