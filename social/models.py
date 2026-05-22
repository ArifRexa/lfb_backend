"""
apps/social/models.py

Paste this into your Django social app. Adjust imports for your project's
client and user app paths.

Assumptions:
- 'client' app has 'Client' model with has_social_contract field, calendar_color, brand_kit JSON
- 'users' app has Scout's User model
"""

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.contrib.postgres.fields import ArrayField
from django.db import models
from app.utils.mixins.models import ModelMixin, StatusTimestampMixin

from .constants import (
    BatchStatusChoices,
    BriefStatusChoices,
    ChecklistTypeChoices,
    ConceptStatusChoices,
    ContentStatusChoices,
    FormatChoices,
    ItemStatusChoices,
    PlatformChoices,
    RequestStatusChoices,
    ShootStatusChoices,
)
# === Core models ===


class Concept(StatusTimestampMixin, ModelMixin):
    """An idea for content. Lives across multiple statuses from raw idea to deployed."""

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        related_name="social_concepts",
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    direction = models.TextField(blank=True)

    format = models.CharField(max_length=24, choices=FormatChoices.choices)
    platforms = ArrayField(
        models.CharField(max_length=24, choices=PlatformChoices.choices),
        default=list,
        blank=True,
    )
    themes = models.JSONField(default=list, blank=True, null=True)

    status = models.CharField(
        max_length=24,
        choices=ConceptStatusChoices.choices,
        default=ConceptStatusChoices.RAW_IDEA,
    )

    raw_idea_at = models.DateTimeField(auto_now_add=True, editable=False)
    scoped_at = models.DateTimeField(null=True, blank=True, editable=False)
    preview_ready_at = models.DateTimeField(null=True, blank=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    selected_at = models.DateTimeField(null=True, blank=True, editable=False)
    rejected_at = models.DateTimeField(null=True, blank=True, editable=False)
    deferred_at = models.DateTimeField(null=True, blank=True, editable=False)
    archived_at = models.DateTimeField(null=True, blank=True, editable=False)
    captured_at = models.DateTimeField(null=True, blank=True, editable=False)
    deployed_at = models.DateTimeField(null=True, blank=True, editable=False)

    batch = models.ForeignKey(
        "ConceptBatch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="concepts",
    )
    proposed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_concepts",
    )

    preview_asset = models.ForeignKey(
        "library.Asset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="preview_concepts",
    )
    final_asset = models.ForeignKey(
        "library.Asset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="final_concepts",
    )

    client_comment = models.TextField(blank=True)
    ordering = models.IntegerField(default=0)

    class Meta:
        ordering = ["batch", "ordering", "-updated_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["batch"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name})"


class ConceptBatch(StatusTimestampMixin, ModelMixin):
    """A weekly batch of concepts sent to a client for selection."""

    client = models.ForeignKey("user.ClientUser", on_delete=models.PROTECT)
    week_of = models.DateField(
        null=True,
        blank=True,
    )
    deadline = models.DateTimeField(
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=24,
        choices=BatchStatusChoices.choices,
        default=BatchStatusChoices.DRAFT,
    )

    draft_at = models.DateTimeField(auto_now_add=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    client_reviewing_at = models.DateTimeField(null=True, blank=True, editable=False)
    finalized_at = models.DateTimeField(null=True, blank=True, editable=False)
    revision_requested_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-week_of"]
        unique_together = [("client", "week_of")]

    def __str__(self):
        return f"{self.client.name} batch for week of {self.week_of}"


class Shoot(StatusTimestampMixin, ModelMixin):
    """A scheduled capture session."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="shoots"
    )
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    location = models.CharField(max_length=200)
    location_address = models.CharField(max_length=400, blank=True)

    concepts = models.ManyToManyField(
        Concept, related_name="shoots", through="ShootConcept"
    )
    status = models.CharField(
        max_length=24,
        choices=ShootStatusChoices.choices,
        default=ShootStatusChoices.SCHEDULED,
    )

    scheduled_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_prep_at = models.DateTimeField(null=True, blank=True, editable=False)
    ready_at = models.DateTimeField(null=True, blank=True, editable=False)
    captured_at = models.DateTimeField(null=True, blank=True, editable=False)
    assets_uploaded_at = models.DateTimeField(null=True, blank=True, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-date"]

    # def save(self, *args, **kwargs):
    #     """On first save, auto-generate the default checklist items."""
    #     is_new = self.pk is None
    #     super().save(*args, **kwargs)

    #    if is_new:
    #        self._auto_generate_checklist()

    def _auto_generate_checklist(self):
        """Populate the default 6 (or 7 for Murphy) checklist items."""
        is_toyota_tier = self.client.name.lower().startswith("murphy")

        defaults = [
            (1, "system", "Confirm shoot date and location", None),
            (2, "system", "Approve shot list", None),
            (3, "client_action", "Block off store during shoot hours", None),
            (4, "client_action", "Sign model + location release form", None),
            (5, "system", "Trainer shirts on-site (product)", None),
            (6, "manual", "Optional - on-camera staff appearance", None),
        ]
        if is_toyota_tier:
            defaults.append(
                (7, "manual", "Provide context doc for caption writing", None)
            )

        for order, item_type, title, deadline in defaults:
            ShootChecklistItem.objects.create(
                shoot=self,
                ordering=order,
                item_type=item_type,
                title=title,
                status="pending",
                deadline=deadline,
            )


class ShootConcept(ModelMixin):
    concept = models.ForeignKey(Concept, on_delete=models.CASCADE)
    shoot = models.ForeignKey(Shoot, on_delete=models.CASCADE)


class ShootCrew(models.Model):
    """Through-table for Shoot crew assignments (role per user)."""

    shoot = models.ForeignKey(Shoot, on_delete=models.CASCADE, related_name="crew")
    user = models.ForeignKey(
        "user.User", on_delete=models.CASCADE, related_name="social_shoots"
    )
    role = models.CharField(max_length=64)

    class Meta:
        unique_together = [("shoot", "user")]

    def __str__(self):
        return f"{self.user} as {self.role} on shoot {self.shoot.pk}"


class ShootChecklistItem(StatusTimestampMixin, ModelMixin):
    """Pre-production tasks per shoot."""

    shoot = models.ForeignKey(
        Shoot, on_delete=models.CASCADE, related_name="checklist_items"
    )
    ordering = models.IntegerField()
    item_type = models.CharField(max_length=24, choices=ChecklistTypeChoices.choices)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=ItemStatusChoices.choices,
        default=ItemStatusChoices.PENDING,
    )
    deadline = models.DateTimeField(null=True, blank=True)
    docusign_envelope_id = models.CharField(max_length=128, blank=True)

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    skipped_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["shoot", "ordering"]

    def __str__(self):
        return f"{self.title} ({self.status})"


class ContentItem(StatusTimestampMixin, ModelMixin):
    """A specific piece of content scheduled for deployment."""

    STATUS_TIMESTAMP_FIELD_MAP = {"scheduled": "scheduled_status_at"}

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="content_items"
    )
    concept = models.ForeignKey(
        Concept, on_delete=models.PROTECT, related_name="content_items"
    )
    title = models.CharField(max_length=200)
    platform = models.CharField(max_length=24, choices=PlatformChoices.choices)
    scheduled_at = models.DateTimeField()

    owner = models.ForeignKey(
        "user.User",
        on_delete=models.PROTECT,
        related_name="owned_content_items",
    )

    status = models.CharField(
        max_length=24,
        choices=ContentStatusChoices.choices,
        default=ContentStatusChoices.DRAFT,
    )

    draft_at = models.DateTimeField(auto_now_add=True, editable=False)
    scheduled_status_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_production_at = models.DateTimeField(null=True, blank=True, editable=False)
    ready_to_deploy_at = models.DateTimeField(null=True, blank=True, editable=False)
    pending_client_review_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    deployed_at = models.DateTimeField(null=True, blank=True, editable=False)
    deployed_asset_url = models.URLField(blank=True)
    deployed_platform_id = models.CharField(max_length=128, blank=True)
    deliverable_asset_url = models.URLField(
        blank=True
    )  # from Mariel's static design briefs

    class Meta:
        ordering = ["scheduled_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["scheduled_at"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name}, {self.platform})"


class DateChangeRequest(StatusTimestampMixin, ModelMixin):
    """A client-initiated request to move a ContentItem's date."""

    content_item = models.ForeignKey(
        ContentItem, on_delete=models.CASCADE, related_name="date_change_requests"
    )
    requested_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    requested_by_name = models.CharField(max_length=200, blank=True)

    current_date = models.DateField()
    requested_date = models.DateField()
    reason = models.TextField(blank=True)

    status = models.CharField(
        max_length=16,
        choices=RequestStatusChoices.choices,
        default=RequestStatusChoices.PENDING,
    )

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    declined_at = models.DateTimeField(null=True, blank=True, editable=False)
    decision_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Change {self.content_item} from {self.current_date} to {self.requested_date}"


class PerformanceMetric(models.Model):
    """A single snapshot: one metric capture, one item, one timestamp."""

    content_item = models.ForeignKey(
        ContentItem, on_delete=models.CASCADE, related_name="metrics"
    )
    captured_at = models.DateTimeField()

    reach = models.IntegerField(default=0)
    impressions = models.IntegerField(default=0)
    engagement_count = models.IntegerField(default=0)
    engagement_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    saves = models.IntegerField(default=0)
    shares = models.IntegerField(default=0)
    comments = models.IntegerField(default=0)

    raw_payload = models.JSONField(
        default=dict
    )  # full platform API response for debugging

    class Meta:
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["content_item", "captured_at"]),
        ]

    def __str__(self):
        return f"{self.content_item} @ {self.captured_at}"


class PerformanceReport(models.Model):
    """Pre-generated narrative report per client per period."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.PROTECT, related_name="performance_reports"
    )
    period_start = models.DateField()
    period_end = models.DateField()
    period_type = models.CharField(max_length=16, default="weekly")  # weekly | monthly

    narrative = models.TextField()
    strategic_insights = models.TextField(
        blank=True
    )  # only set for portfolio-level reports

    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-period_end"]
        unique_together = [("client", "period_start", "period_end", "period_type")]

    def __str__(self):
        return f"{self.client.name} {self.period_type} {self.period_start} to {self.period_end}"


class StaticDesignBrief(StatusTimestampMixin, ModelMixin):
    """Mariel's task surface."""

    parent_concept = models.ForeignKey(
        Concept,
        on_delete=models.PROTECT,
        related_name="design_briefs",
        null=True,
        blank=True,  # null allowed for manual ad/print briefs
    )
    client = models.ForeignKey("user.ClientUser", on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    deliverable_spec = models.TextField()
    direction = models.TextField()

    due_date = models.DateField()
    deploy_date = models.DateField(
        null=True, blank=True
    )  # tied to ContentItem.scheduled_at

    assigned_to = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_design_briefs",
    )
    requester = models.ForeignKey(
        "user.User",
        on_delete=models.PROTECT,
        related_name="requested_design_briefs",
    )

    status = models.CharField(
        max_length=16,
        choices=BriefStatusChoices.choices,
        default=BriefStatusChoices.QUEUED,
    )

    queued_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    review_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)

    final_asset_url = models.URLField(blank=True)
    revision_history = models.JSONField(default=list)  # list of {at, by, comment}

    class Meta:
        ordering = ["due_date"]
        indexes = [
            models.Index(fields=["status", "assigned_to"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.client.name} ({self.status})"


class ClientFeed(ModelMixin):
    """Surface for the portal 'From LFB' stream — captures client-visible events."""

    client = models.ForeignKey(
        "user.ClientUser", on_delete=models.CASCADE, related_name="feed_entries"
    )
    event_type = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    object_id = models.PositiveIntegerField(null=True, blank=True)
    related_object = GenericForeignKey("content_type", "object_id")

    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "is_read"]),
            models.Index(fields=["content_type", "object_id"]),
        ]

    def __str__(self):
        return f"[{self.event_type}] {self.title}"
