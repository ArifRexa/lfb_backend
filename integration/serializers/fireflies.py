"""
Serializers for Fireflies integration.
"""

from rest_framework import serializers

from integration.models import FirefliesMeeting, MeetingAttachment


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


class MeetingAttachmentSerializer(serializers.ModelSerializer):
    """Multipart upload serializer for meeting visual/document attachments."""

    file = serializers.FileField()

    class Meta:
        model = MeetingAttachment
        fields = [
            "id",
            "meeting",
            "file",
            "file_name",
            "file_type",
            "file_size",
            "context_item_id",
            "uploaded_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "meeting",
            "file_name",
            "file_type",
            "file_size",
            "uploaded_by",
            "created_at",
            "updated_at",
        ]

    def create(self, validated_data: dict) -> MeetingAttachment:
        file = validated_data["file"]
        validated_data["file_name"] = file.name
        validated_data["file_type"] = getattr(file, "content_type", None) or ""
        validated_data["file_size"] = getattr(file, "size", 0) or 0
        if "uploaded_by" not in validated_data:
            validated_data["uploaded_by"] = self.context["request"].user
        return super().create(validated_data)
