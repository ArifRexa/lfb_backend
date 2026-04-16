"""
LangChain tools for Fireflies meeting data queries.
Provides AI agents with capabilities to search, analyze, and retrieve Fireflies meeting information.
"""

from typing import Any, Dict, List, Optional, Type
from asgiref.sync import sync_to_async
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool

from integration.services import FirefliesMeetingService


# =============================================================================
# FIREFLIES MEETING QUERY TOOLS
# =============================================================================


class SearchFirefliesMeetingsInput(BaseModel):
    """Input schema for SearchFirefliesMeetingsTool."""

    query: Optional[str] = Field(
        default=None,
        description="Search query for meeting title, organizer, or transcript content",
    )
    organizer_email: Optional[str] = Field(
        default=None, description="Filter by organizer email address"
    )
    participant_email: Optional[str] = Field(
        default=None, description="Filter by participant email address"
    )
    date_from: Optional[str] = Field(
        default=None, description="Show meetings from this date (YYYY-MM-DD)"
    )
    date_to: Optional[str] = Field(
        default=None, description="Show meetings until this date (YYYY-MM-DD)"
    )
    is_processed: Optional[bool] = Field(
        default=None, description="Filter by processing status (true/false)"
    )
    limit: int = Field(default=20, description="Maximum number of results to return")


class SearchFirefliesMeetingsTool(BaseTool):
    """
    Search and filter Fireflies meetings by various criteria.
    Use this to find meetings by date, participant, organizer, or content.
    """

    name: str = "search_fireflies_meetings"
    description: str = """
    Search through Fireflies meeting records. You can filter by:
    - Text search in titles, organizers, or transcripts
    - Organizer email
    - Participant email
    - Date ranges
    - Processing status

    Returns a list of matching meetings with key details.
    """
    args_schema: Type[BaseModel] = SearchFirefliesMeetingsInput

    def _run(
        self,
        query: Optional[str] = None,
        organizer_email: Optional[str] = None,
        participant_email: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        is_processed: Optional[bool] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        return FirefliesMeetingService.search_meetings(
            query=query,
            organizer_email=organizer_email,
            participant_email=participant_email,
            date_from=date_from,
            date_to=date_to,
            is_processed=is_processed,
            limit=limit,
        )

    async def _arun(
        self,
        query: Optional[str] = None,
        organizer_email: Optional[str] = None,
        participant_email: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        is_processed: Optional[bool] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        return await sync_to_async(self._run)(
            query,
            organizer_email,
            participant_email,
            date_from,
            date_to,
            is_processed,
            limit,
        )


class GetFirefliesMeetingDetailsInput(BaseModel):
    """Input schema for GetFirefliesMeetingDetailsTool."""

    meeting_id: int = Field(description="Database ID of the meeting to retrieve")


class GetFirefliesMeetingDetailsTool(BaseTool):
    """
    Get detailed information about a specific Fireflies meeting.
    Use this when you need full transcript, summary, and metadata for a meeting.
    """

    name: str = "get_fireflies_meeting_details"
    description: str = """
    Retrieve complete details for a specific Fireflies meeting including:
    - Full transcript text
    - AI-generated summary
    - Action items and topics
    - Participants and organizer info
    - Processing status and results

    Use this when someone asks for details about a specific meeting.
    """
    args_schema: Type[BaseModel] = GetFirefliesMeetingDetailsInput

    def _run(self, meeting_id: int) -> Optional[Dict[str, Any]]:
        return FirefliesMeetingService.get_meeting_details(meeting_id)

    async def _arun(self, meeting_id: int) -> Optional[Dict[str, Any]]:
        return await sync_to_async(self._run)(meeting_id)


class GetFirefliesStatisticsTool(BaseTool):
    """
    Get statistics and analytics about Fireflies meetings.
    Use this to answer questions about meeting volume, processing status, etc.
    """

    name: str = "get_fireflies_statistics"
    description: str = """
    Get comprehensive statistics about Fireflies meetings including:
    - Total meeting counts
    - Processing status breakdown
    - Recent activity (last 7 days)
    - Top organizers
    - Meetings by date trends

    Use this for overview questions like "How many meetings do we have?" or "What's the processing status?"
    """

    def _run(self) -> Dict[str, Any]:
        return FirefliesMeetingService.get_meeting_statistics()

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._run)()


class FindMeetingsByParticipantInput(BaseModel):
    """Input schema for FindMeetingsByParticipantTool."""

    participant_name: str = Field(description="Name of the participant to search for")
    limit: int = Field(default=10, description="Maximum number of results to return")


class FindMeetingsByParticipantTool(BaseTool):
    """
    Find all meetings where a specific person participated.
    Use this when someone asks about meetings involving a particular person.
    """

    name: str = "find_meetings_by_participant"
    description: str = """
    Search for meetings where a specific person was involved.
    Searches both organizer and participant lists.
    Returns meeting details with transcript previews.

    Perfect for questions like "What meetings did Alexandra attend?" or "Show me John's meetings."
    """
    args_schema: Type[BaseModel] = FindMeetingsByParticipantInput

    def _run(self, participant_name: str, limit: int = 10) -> List[Dict[str, Any]]:
        return FirefliesMeetingService.find_meeting_by_participant(
            participant_name, limit
        )

    async def _arun(
        self, participant_name: str, limit: int = 10
    ) -> List[Dict[str, Any]]:
        return await sync_to_async(self._run)(participant_name, limit)


class GetTodaysFirefliesMeetingsTool(BaseTool):
    """
    Get all Fireflies meetings from today.
    Quick access to today's meeting records.
    """

    name: str = "get_todays_fireflies_meetings"
    description: str = """
    Get all Fireflies meetings recorded today.
    Returns meetings with titles, organizers, and processing status.
    Use this for daily meeting overviews.
    """

    def _run(self) -> Dict[str, Any]:
        from datetime import date

        today = date.today().isoformat()
        return FirefliesMeetingService.search_meetings(
            date_from=today, date_to=today, limit=50
        )

    async def _arun(self) -> Dict[str, Any]:
        return await sync_to_async(self._run)()
