"""
Fireflies context injection models for Bravo proactive suggestions and transcript processing.
"""

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models

from app.utils.mixins.models import ModelMixin


class FirefliesMeetingIngestionSource(models.TextChoices):
    WEBHOOK = "webhook", "Webhook"
    MARKDOWN_UPLOAD = "markdown_upload", "Markdown upload"
    LINK_ATTACH = "link_attach", "Link attach"


class FirefliesContextInjectionStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    EXTRACTED = "extracted", "Extracted"
    CONFIRMED = "confirmed", "Confirmed"
    SKIPPED = "skipped", "Skipped"
    FAILED = "failed", "Failed"


class FirefliesContextInitiationSource(models.TextChoices):
    WEBHOOK = "webhook", "Webhook"
    LINK = "link", "Fireflies link"
    MARKDOWN = "markdown", "Markdown upload"
    PROACTIVE = "proactive", "Proactive suggestion"


class MatchedEntityType(models.TextChoices):
    USER = "user", "Staff user"
    CLIENT_USER = "client_user", "Client user"
    CLIENT_PROFILE = "client_profile", "Client profile"
    VENDOR = "vendor", "Vendor"


class ParticipantMatchMethod(models.TextChoices):
    EMAIL_EXACT = "email_exact", "Email exact"
    ALIAS = "alias", "Participant alias"
    FIRST_NAME = "first_name", "First name"
    FUZZY = "fuzzy", "Fuzzy name"
    NAME_FRAGMENT = "name_fragment", "Name fragment"


class FirefliesContextInjection(ModelMixin):
    """
    Records transcript context attached to a Scout object (badge, task, project, etc.).

    One row per (meeting, target object). Phase 1 uses pending/confirmed/skipped/failed;
    ``extracted`` is reserved for Phase 2 LLM extraction.
    """

    meeting = models.ForeignKey(
        "integration.FirefliesMeeting",
        on_delete=models.CASCADE,
        related_name="context_injections",
    )
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="fireflies_context_injections",
    )
    object_id = models.PositiveIntegerField()
    target_object = GenericForeignKey("content_type", "object_id")

    status = models.CharField(
        max_length=20,
        choices=FirefliesContextInjectionStatus.choices,
        default=FirefliesContextInjectionStatus.PENDING,
        db_index=True,
    )
    initiation_source = models.CharField(
        max_length=20,
        choices=FirefliesContextInitiationSource.choices,
        help_text="How the user attached this meeting to the target object (set explicitly per flow)",
    )
    initiated_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fireflies_context_injections_initiated",
    )

    extracted_items = models.JSONField(
        default=list,
        blank=True,
        help_text="Phase 2: raw LLM extraction output per item",
    )
    confirmed_items = models.JSONField(
        default=list,
        blank=True,
        help_text="User-confirmed items after review",
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Auxiliary context (prompt key, match hints, etc.)",
    )

    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fireflies_context_injections_confirmed",
    )

    class Meta:
        db_table = "integration_fireflies_context_injections"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["content_type", "object_id", "status"]),
            models.Index(fields=["meeting", "status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["meeting", "content_type", "object_id"],
                name="uniq_fireflies_context_injection_meeting_target",
            ),
        ]

    def __str__(self):
        return (
            f"FirefliesContextInjection(meeting={self.meeting_id}, "
            f"target={self.content_type_id}:{self.object_id}, status={self.status})"
        )


class FirefliesMeetingParticipantIndex(ModelMixin):
    """
    Maps Fireflies meeting participants to Scout entities for proactive suggestions.
    """

    meeting = models.ForeignKey(
        "integration.FirefliesMeeting",
        on_delete=models.CASCADE,
        related_name="participant_index_entries",
    )
    participant_name = models.CharField(max_length=255, blank=True, default="")
    participant_email = models.CharField(max_length=255, blank=True, default="")
    participant_key = models.CharField(
        max_length=255,
        db_index=True,
        help_text="Normalized dedup key (email lower or name lower)",
    )

    matched_entity_type = models.CharField(
        max_length=32,
        choices=MatchedEntityType.choices,
        db_index=True,
    )
    matched_entity_id = models.PositiveIntegerField(db_index=True)
    match_method = models.CharField(
        max_length=32,
        choices=ParticipantMatchMethod.choices,
    )
    confidence = models.FloatField(default=1.0)

    meeting_date = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Denormalized from meeting for 48h window queries",
    )

    class Meta:
        db_table = "integration_fireflies_participant_index"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["matched_entity_type", "matched_entity_id", "meeting_date"],
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "meeting",
                    "participant_key",
                    "matched_entity_type",
                    "matched_entity_id",
                ],
                name="uniq_fireflies_participant_index_match",
            ),
        ]

    def __str__(self):
        return (
            f"ParticipantIndex(meeting={self.meeting_id}, "
            f"{self.matched_entity_type}:{self.matched_entity_id})"
        )


class FirefliesContextSuggestionDismissal(ModelMixin):
    """Per-user dismiss of a proactive Fireflies suggestion for a target object."""

    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="fireflies_context_dismissals",
    )
    meeting = models.ForeignKey(
        "integration.FirefliesMeeting",
        on_delete=models.CASCADE,
        related_name="context_suggestion_dismissals",
    )
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="fireflies_context_dismissals",
    )
    object_id = models.PositiveIntegerField()
    target_object = GenericForeignKey("content_type", "object_id")

    class Meta:
        db_table = "integration_fireflies_context_dismissals"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "meeting", "content_type", "object_id"],
                name="uniq_fireflies_context_dismissal_user_meeting_target",
            ),
        ]

    def __str__(self):
        return (
            f"Dismissal(user={self.user_id}, meeting={self.meeting_id}, "
            f"target={self.content_type_id}:{self.object_id})"
        )
