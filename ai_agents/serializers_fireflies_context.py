"""
Serializers for Fireflies context injection APIs (Phase 1).
"""

from rest_framework import serializers


class FirefliesContextTargetSerializer(serializers.Serializer):
    app_label = serializers.CharField(max_length=64)
    content_type = serializers.CharField(max_length=64)
    object_id = serializers.IntegerField(min_value=1)


class FirefliesContextAttachLinkSerializer(FirefliesContextTargetSerializer):
    meeting_db_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
    )
    fireflies_id = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=100,
        default="",
    )
    meeting_url = serializers.URLField(
        required=False,
        allow_blank=True,
        max_length=500,
        default="",
    )

    def validate(self, attrs):
        meeting_db_id = attrs.get("meeting_db_id")
        fireflies_id = (attrs.get("fireflies_id") or "").strip()
        meeting_url = (attrs.get("meeting_url") or "").strip()
        attrs["fireflies_id"] = fireflies_id
        attrs["meeting_url"] = meeting_url

        identifiers = [
            bool(meeting_db_id),
            bool(fireflies_id),
            bool(meeting_url),
        ]
        if sum(identifiers) != 1:
            raise serializers.ValidationError(
                "Provide exactly one of meeting_db_id, fireflies_id, or meeting_url."
            )
        return attrs


class FirefliesContextDismissSerializer(FirefliesContextTargetSerializer):
    meeting_db_id = serializers.IntegerField(min_value=1)


class FirefliesContextUploadMarkdownSerializer(FirefliesContextTargetSerializer):
    """
    Multipart upload of a .md transcript for context injection.

    Validation mirrors quoting.ProposalFromMarkdownSerializer file rules
    (.md extension, max 10MB) without importing quoting serializers.
    """

    file = serializers.FileField(required=True, help_text="Markdown transcript file (.md)")
    title = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
        default="",
    )
    meeting_date = serializers.DateTimeField(required=False, allow_null=True)

    def validate_file(self, value):
        name = (getattr(value, "name", "") or "").lower()
        if not name.endswith(".md"):
            raise serializers.ValidationError(
                "File must be a Markdown file with .md extension"
            )
        max_size = 10 * 1024 * 1024  # 10MB
        if value.size > max_size:
            raise serializers.ValidationError(
                f"File size must not exceed {max_size / (1024 * 1024):.0f}MB"
            )
        return value
