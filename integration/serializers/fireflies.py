"""
Serializers for Fireflies integration.
"""

from rest_framework import serializers
from integration.models import FirefliesMeeting


class FirefliesMeetingSerializer(serializers.ModelSerializer):
    """
    Serializer for Fireflies meeting transcripts.
    """

    class Meta:
        model = FirefliesMeeting
        fields = [
            "id",
            "fireflies_id",
            "event_type",
            "client_reference_id",
            "title",
            "meeting_date",
            "meeting_url",
            "duration_minutes",
            "transcript_text",
            "transcript_json",
            "summary",
            "action_items",
            "questions",
            "topics",
            "participants",
            "organizer_email",
            "recording_url",
            "is_processed",
            "processing_status",
            "processing_result",
            "status",
            "recorded_by",
            "passed_to",
            "project",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "fireflies_id",
            "event_type",
            "created_at",
            "updated_at",
        ]
