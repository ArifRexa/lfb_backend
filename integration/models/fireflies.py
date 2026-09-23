"""
Fireflies integration models for storing meeting transcripts and webhook events.
"""

from django.db import models
from django.conf import settings
from app.utils.mixins.models import ModelMixin
from project.models import Project


class FirefliesMeeting(ModelMixin):
    """
    Stores meeting transcripts received from Fireflies.ai webhooks.
    Each meeting contains transcript, summary, action items, and metadata.
    """

    FIREFLIES_EVENT_TYPES = [
        ("transcription_completed", "Transcription Completed"),
    ]

    INTAKE_STATUS_CHOICES = [
        ("intake_pending", "Waiting for client assignment"),
        ("processing", "Extracting action items"),
        ("processed", "Complete"),
        ("disregarded", "Disregarded by user"),
    ]

    INGESTION_SOURCE_CHOICES = [
        ("webhook", "Webhook"),
        ("markdown_upload", "Markdown upload"),
        ("link_attach", "Link attach"),
    ]

    fireflies_id = models.CharField(
        max_length=100,
        unique=True,
        db_index=True,
        help_text="Fireflies meeting/transcript ID",
    )
    event_type = models.CharField(
        max_length=50,
        choices=FIREFLIES_EVENT_TYPES,
        default="transcription_completed",
        help_text="Type of webhook event received",
    )
    client_reference_id = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        help_text="Custom reference ID from Fireflies upload",
    )
    ingestion_source = models.CharField(
        max_length=20,
        choices=INGESTION_SOURCE_CHOICES,
        default="webhook",
        help_text="How this meeting record entered Scout",
    )
    title = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Meeting title from Fireflies",
    )
    meeting_date = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the meeting took place",
    )
    meeting_url = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        help_text="URL to view meeting on Fireflies",
    )
    duration_minutes = models.IntegerField(
        blank=True,
        null=True,
        help_text="Meeting duration in minutes",
    )
    transcript_text = models.TextField(
        blank=True,
        null=True,
        help_text="Full transcript text",
    )
    transcript_json = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured transcript with speaker segments",
    )
    summary = models.TextField(
        blank=True,
        null=True,
        help_text="AI-generated meeting summary",
    )
    action_items = models.JSONField(
        default=list,
        blank=True,
        help_text="Extracted action items from meeting",
    )
    questions = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions asked during meeting",
    )
    topics = models.JSONField(
        default=list,
        blank=True,
        help_text="Topics discussed in meeting",
    )
    participants = models.JSONField(
        default=list,
        blank=True,
        help_text="List of meeting participants with email",
    )
    organizer_email = models.EmailField(
        blank=True,
        null=True,
        help_text="Email of meeting organizer",
    )
    recording_url = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        help_text="URL to meeting recording audio",
    )
    is_processed = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether transcript has been processed by AI",
    )
    processing_status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("processing", "Processing"),
            ("completed", "Completed"),
            ("failed", "Failed"),
        ],
        default="pending",
        db_index=True,
        help_text="Current processing status",
    )
    processing_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Result from AI processing (orders created, tasks, etc.)",
    )
    status = models.CharField(
        max_length=20,
        choices=INTAKE_STATUS_CHOICES,
        default="intake_pending",
        db_index=True,
        help_text="Meeting lifecycle status (intake -> processing -> processed/disregarded)",
    )
    recorded_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="recorded_meetings",
        help_text="Scout user whose Fireflies account recorded the meeting",
    )
    passed_to = models.ManyToManyField(
        "user.User",
        blank=True,
        related_name="passed_meetings",
        help_text="Users this meeting was forwarded to via Pass intake action",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="fireflies_meetings",
        help_text="Project linked to this meeting",
        db_column="linked_project_id",
    )
    # Throttle Iteration 2, duplicate meeting detection
    canonical_meeting = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="duplicates",
        help_text=(
            "If this is a duplicate recording, points to the canonical one. "
            "Duplicates skip action-item extraction."
        ),
    )

    class Meta:
        db_table = "integration_fireflies_meetings"
        verbose_name = "Fireflies Meeting"
        verbose_name_plural = "Fireflies Meetings"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["fireflies_id"]),
            models.Index(fields=["project", "is_processed"]),
            models.Index(fields=["processing_status"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return f"Fireflies: {self.fireflies_id} - {self.title or 'Untitled'}"


class MeetingAttachment(ModelMixin):
    """
    Files attached to a Fireflies meeting record.
    Used when the transcript references a visual/document
    that the extraction couldn't resolve from text alone.
    """

    meeting = models.ForeignKey(
        FirefliesMeeting,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file = models.FileField(upload_to="meeting_attachments/%Y/%m/")
    file_name = models.CharField(max_length=255)
    file_type = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="MIME type: image/png, application/pdf, etc.",
    )
    file_size = models.PositiveIntegerField(default=0, help_text="Size in bytes")
    context_item_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional link to the extraction item that needs visual context",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="meeting_attachments",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"MeetingAttachment({self.file_name}) meeting={self.meeting_id}"
