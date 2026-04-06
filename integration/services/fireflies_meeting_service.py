"""
Service for querying and managing FirefliesMeeting data.
Provides methods for searching, filtering, and analyzing meeting records.
"""

from typing import Any, Dict, List, Optional
from django.db.models import Q, Count, Case, When, IntegerField
from django.db.models.functions import TruncDate
from django.utils import timezone
from datetime import datetime, timedelta
from integration.models import FirefliesMeeting


class FirefliesMeetingService:
    """
    Service for querying FirefliesMeeting records with advanced filtering and analytics.
    """

    @classmethod
    def search_meetings(
        cls,
        query: Optional[str] = None,
        organizer_email: Optional[str] = None,
        participant_email: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        is_processed: Optional[bool] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """
        Search and filter Fireflies meetings.

        Args:
            query: Search in title, organizer email, or transcript
            organizer_email: Filter by organizer email
            participant_email: Filter by participant email (searches in participants JSON)
            date_from: Filter meetings from this date (YYYY-MM-DD)
            date_to: Filter meetings to this date (YYYY-MM-DD)
            is_processed: Filter by processing status
            limit: Maximum results to return

        Returns:
            Dict with meetings list and metadata
        """
        queryset = FirefliesMeeting.objects.all().order_by("-meeting_date")

        # Text search
        if query:
            queryset = queryset.filter(
                Q(title__icontains=query)
                | Q(organizer_email__icontains=query)
                | Q(transcript_text__icontains=query)
            )

        # Organizer filter
        if organizer_email:
            queryset = queryset.filter(organizer_email__icontains=organizer_email)

        # Participant filter
        if participant_email:
            queryset = queryset.filter(participants__icontains=participant_email)

        # Date filters
        if date_from:
            try:
                from_date = datetime.fromisoformat(date_from)
                queryset = queryset.filter(meeting_date__gte=from_date)
            except ValueError:
                pass

        if date_to:
            try:
                to_date = datetime.fromisoformat(date_to)
                queryset = queryset.filter(meeting_date__lte=to_date)
            except ValueError:
                pass

        # Processing status filter
        if is_processed is not None:
            queryset = queryset.filter(is_processed=is_processed)

        # Get total count
        total_count = queryset.count()

        # Apply limit and get results
        meetings = queryset[:limit]

        # Format results
        results = []
        for meeting in meetings:
            results.append(
                {
                    "id": meeting.id,
                    "fireflies_id": meeting.fireflies_id,
                    "title": meeting.title or "Untitled Meeting",
                    "organizer_email": meeting.organizer_email,
                    "meeting_date": str(meeting.meeting_date)
                    if meeting.meeting_date
                    else None,
                    "duration_minutes": meeting.duration_minutes,
                    "is_processed": meeting.is_processed,
                    "processing_status": meeting.processing_status,
                    "transcript_length": len(meeting.transcript_text or ""),
                    "has_summary": bool(meeting.summary),
                    "participant_count": len(meeting.participants or []),
                }
            )

        return {
            "meetings": results,
            "total_count": total_count,
            "returned_count": len(results),
            "query": {
                "search_query": query,
                "organizer_email": organizer_email,
                "participant_email": participant_email,
                "date_from": date_from,
                "date_to": date_to,
                "is_processed": is_processed,
                "limit": limit,
            },
        }

    @classmethod
    def get_meeting_details(cls, meeting_id: int) -> Optional[Dict[str, Any]]:
        """
        Get detailed information about a specific meeting.

        Args:
            meeting_id: Database ID of the meeting

        Returns:
            Detailed meeting data or None if not found
        """
        try:
            meeting = FirefliesMeeting.objects.get(id=meeting_id)

            return {
                "id": meeting.id,
                "fireflies_id": meeting.fireflies_id,
                "title": meeting.title or "Untitled Meeting",
                "event_type": meeting.event_type,
                "client_reference_id": meeting.client_reference_id,
                "organizer_email": meeting.organizer_email,
                "meeting_date": str(meeting.meeting_date)
                if meeting.meeting_date
                else None,
                "meeting_url": meeting.meeting_url,
                "duration_minutes": meeting.duration_minutes,
                "transcript_text": meeting.transcript_text,
                "transcript_json": meeting.transcript_json,
                "summary": meeting.summary,
                "action_items": meeting.action_items,
                "questions": meeting.questions,
                "topics": meeting.topics,
                "participants": meeting.participants,
                "recording_url": meeting.recording_url,
                "is_processed": meeting.is_processed,
                "processing_status": meeting.processing_status,
                "processing_result": meeting.processing_result,
                "linked_project_id": meeting.linked_project.id
                if meeting.linked_project
                else None,
                "linked_project_name": meeting.linked_project.name
                if meeting.linked_project
                else None,
                "created_at": str(meeting.created_at),
                "updated_at": str(meeting.updated_at),
            }
        except FirefliesMeeting.DoesNotExist:
            return None

    @classmethod
    def get_meeting_statistics(cls) -> Dict[str, Any]:
        """
        Get statistics about Fireflies meetings.

        Returns:
            Statistics about meetings, processing status, etc.
        """
        total_meetings = FirefliesMeeting.objects.count()
        processed_meetings = FirefliesMeeting.objects.filter(is_processed=True).count()
        pending_meetings = FirefliesMeeting.objects.filter(
            processing_status="pending"
        ).count()
        failed_meetings = FirefliesMeeting.objects.filter(
            processing_status="failed"
        ).count()

        # Recent meetings (last 7 days)
        week_ago = timezone.now() - timedelta(days=7)
        recent_meetings = FirefliesMeeting.objects.filter(
            created_at__gte=week_ago
        ).count()

        # Meetings by organizer
        organizer_stats = (
            FirefliesMeeting.objects.values("organizer_email")
            .annotate(
                meeting_count=Count("id"),
                processed_count=Count(Case(When(is_processed=True, then=1))),
            )
            .order_by("-meeting_count")[:10]
        )

        # Meetings by date (last 30 days)
        month_ago = timezone.now() - timedelta(days=30)
        date_stats = (
            FirefliesMeeting.objects.filter(created_at__gte=month_ago)
            .annotate(date=TruncDate("created_at"))
            .values("date")
            .annotate(count=Count("id"))
            .order_by("date")
        )

        return {
            "total_meetings": total_meetings,
            "processed_meetings": processed_meetings,
            "pending_meetings": pending_meetings,
            "failed_meetings": failed_meetings,
            "processing_rate": processed_meetings / total_meetings
            if total_meetings > 0
            else 0,
            "recent_meetings_7_days": recent_meetings,
            "top_organizers": list(organizer_stats),
            "meetings_by_date": list(date_stats),
        }

    @classmethod
    def find_meeting_by_participant(
        cls, participant_name: str, limit: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Find meetings where a specific participant was involved.

        Args:
            participant_name: Name of the participant to search for
            limit: Maximum results to return

        Returns:
            List of meetings with participant details
        """
        meetings = FirefliesMeeting.objects.filter(
            Q(participants__icontains=participant_name)
            | Q(organizer_email__icontains=participant_name)
        ).order_by("-meeting_date")[:limit]

        results = []
        for meeting in meetings:
            # Find matching participants
            matching_participants = []
            for participant in meeting.participants or []:
                if isinstance(participant, dict) and participant_name.lower() in (
                    (participant.get("name") or "").lower()
                    or (participant.get("email") or "").lower()
                ):
                    matching_participants.append(participant)
                elif (
                    isinstance(participant, str)
                    and participant_name.lower() in participant.lower()
                ):
                    matching_participants.append({"name": participant})

            results.append(
                {
                    "meeting_id": meeting.id,
                    "title": meeting.title or "Untitled Meeting",
                    "meeting_date": str(meeting.meeting_date)
                    if meeting.meeting_date
                    else None,
                    "organizer_email": meeting.organizer_email,
                    "matching_participants": matching_participants,
                    "transcript_preview": (meeting.transcript_text or "")[:200] + "..."
                    if meeting.transcript_text
                    else "",
                }
            )

        return results
