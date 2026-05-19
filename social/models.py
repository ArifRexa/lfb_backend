"""
apps/social/models.py

Paste this into your Django social app. Adjust imports for your project's
client and user app paths.

Assumptions:
- 'client' app has 'Client' model with has_social_contract field, calendar_color, brand_kit JSON
- 'users' app has Scout's User model
"""

from django.db import models
from app.utils.mixins.models import ModelMixin

from .mixins import StatusTimestampMixin

# === Choice constants ===

CONCEPT_STATUSES = [
    ("raw_idea", "Raw idea"),
    ("scoped", "Scoped"),
    ("preview_ready", "Preview ready"),
    ("sent", "Sent to client"),
    ("selected", "Selected by client"),
    ("rejected", "Rejected by client"),
    ("deferred", "Deferred by client"),
    ("archived", "Archived"),
    ("captured", "Captured (shot completed)"),
    ("deployed", "Deployed"),
]

FORMAT_CHOICES = [
    ("reel", "Reel"),
    ("carousel", "Carousel"),
    ("story", "Story"),
    ("static_grid", "Static grid post"),
    ("tiktok", "TikTok video"),
]

BATCH_STATUSES = [
    ("drafting", "Drafting"),
    ("sent", "Sent to client"),
    ("client_reviewing", "Client reviewing"),
    ("finalized", "Finalized"),
    ("revision_requested", "Revision requested (Toyota tier)"),
]

SHOOT_STATUSES = [
    ("scheduled", "Scheduled"),
    ("in_prep", "In prep"),
    ("ready", "Ready to shoot"),
    ("captured", "Captured"),
    ("assets_uploaded", "Assets uploaded"),
    ("complete", "Complete"),
    ("cancelled", "Cancelled"),
]

CHECKLIST_TYPES = [
    ("system", "System-tracked"),
    ("client_action", "Client action required"),
    ("manual", "Manual / optional"),
]

ITEM_STATUSES = [
    ("pending", "Pending"),
    ("completed", "Complete"),
    ("skipped", "Skipped"),
]

PLATFORM_CHOICES = [
    ("ig_reel", "Instagram Reel"),
    ("ig_carousel", "Instagram Carousel"),
    ("ig_story", "Instagram Story"),
    ("ig_grid", "Instagram Grid Post"),
    ("fb_post", "Facebook Post"),
    ("fb_story", "Facebook Story"),
    ("tiktok", "TikTok"),
    ("yt_short", "YouTube Short"),
]

CONTENT_STATUSES = [
    ("draft", "Draft"),
    ("scheduled", "Scheduled"),
    ("in_production", "In production"),
    ("ready_to_deploy", "Ready to deploy"),
    ("pending_client_review", "Pending client review (Toyota tier)"),
    ("deployed", "Deployed"),
]

REQUEST_STATUSES = [
    ("pending", "Pending"),
    ("approved", "Approved"),
    ("declined", "Declined"),
]

BRIEF_STATUSES = [
    ("queued", "Queued"),
    ("in_progress", "In progress"),
    ("review", "Review"),
    ("delivered", "Delivered"),
]


# === Core models ===


class Concept(ModelMixin):
    """An idea for content. Lives across multiple statuses from raw idea to deployed."""

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        related_name="social_concepts",
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    direction = models.TextField(blank=True)

    format = models.CharField(max_length=24, choices=FORMAT_CHOICES)
    platforms = models.JSONField(default=list)
    themes = models.JSONField(default=list)

    status = models.CharField(
        max_length=24, choices=CONCEPT_STATUSES, default="raw_idea"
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
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_concepts",
    )

    preview_asset_url = models.URLField(blank=True)
    final_asset_url = models.URLField(blank=True)

    client_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["batch"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name})"


class ConceptBatch(ModelMixin):
    """A weekly batch of concepts sent to a client for selection."""

    client = models.ForeignKey("client.Client", on_delete=models.PROTECT)
    week_of = models.DateField()
    deadline = models.DateTimeField()
    status = models.CharField(max_length=24, choices=BATCH_STATUSES, default="drafting")

    drafting_at = models.DateTimeField(auto_now_add=True, editable=False)
    sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    client_reviewing_at = models.DateTimeField(null=True, blank=True, editable=False)
    finalized_at = models.DateTimeField(null=True, blank=True, editable=False)
    revision_requested_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-week_of"]
        unique_together = [("client", "week_of")]

    def __str__(self):
        return f"{self.client.name} batch for week of {self.week_of}"


class Shoot(ModelMixin):
    """A scheduled capture session."""

    client = models.ForeignKey("client.Client", on_delete=models.PROTECT)
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    location = models.CharField(max_length=200)
    location_address = models.CharField(max_length=400, blank=True)

    concepts = models.ManyToManyField(Concept, related_name="shoots")
    crew = models.ManyToManyField(
        "users.User", through="ShootCrew", related_name="social_shoots"
    )

    status = models.CharField(
        max_length=24, choices=SHOOT_STATUSES, default="scheduled"
    )

    scheduled_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_prep_at = models.DateTimeField(null=True, blank=True, editable=False)
    ready_at = models.DateTimeField(null=True, blank=True, editable=False)
    captured_at = models.DateTimeField(null=True, blank=True, editable=False)
    assets_uploaded_at = models.DateTimeField(null=True, blank=True, editable=False)
    complete_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"{self.client.name} - {self.date}"

    def save(self, *args, **kwargs):
        """On first save, auto-generate the default checklist items."""
        is_new = self.pk is None
        super().save(*args, **kwargs)

        if is_new:
            self._auto_generate_checklist()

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
                sort_order=order,
                item_type=item_type,
                title=title,
                status="pending",
                deadline=deadline,
            )


class ShootCrew(models.Model):
    """Through-table for Shoot.crew with role label."""

    shoot = models.ForeignKey(Shoot, on_delete=models.CASCADE)
    member = models.ForeignKey("users.User", on_delete=models.CASCADE)
    role_label = models.CharField(max_length=64)

    class Meta:
        unique_together = [("shoot", "member")]

    def __str__(self):
        return f"{self.member} as {self.role_label} on shoot {self.shoot.pk}"


class ShootChecklistItem(ModelMixin):
    """Pre-production tasks per shoot."""

    STATUS_TIMESTAMP_FIELD_MAP = {"complete": "completed_at"}

    shoot = models.ForeignKey(
        Shoot, on_delete=models.CASCADE, related_name="checklist_items"
    )
    sort_order = models.IntegerField()
    item_type = models.CharField(max_length=24, choices=CHECKLIST_TYPES)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=ITEM_STATUSES, default="pending")
    deadline = models.DateTimeField(null=True, blank=True)
    docusign_envelope_id = models.CharField(max_length=128, blank=True)

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    skipped_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["shoot", "sort_order"]

    def __str__(self):
        return f"{self.title} ({self.status})"


class ContentItem(StatusTimestampMixin, models.Model):
    """A specific piece of content scheduled for deployment."""

    STATUS_TIMESTAMP_FIELD_MAP = {"scheduled": "scheduled_status_at"}

    client = models.ForeignKey(
        "client.Client", on_delete=models.PROTECT, related_name="content_items"
    )
    concept = models.ForeignKey(
        Concept, on_delete=models.PROTECT, related_name="content_items"
    )
    title = models.CharField(max_length=200)
    platform = models.CharField(max_length=24, choices=PLATFORM_CHOICES)
    scheduled_at = models.DateTimeField()

    owner = models.ForeignKey(
        "users.User",
        on_delete=models.PROTECT,
        related_name="owned_content_items",
    )

    status = models.CharField(max_length=24, choices=CONTENT_STATUSES, default="draft")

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

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["scheduled_at"]
        indexes = [
            models.Index(fields=["status", "client"]),
            models.Index(fields=["scheduled_at"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.client.name}, {self.platform})"


class DateChangeRequest(StatusTimestampMixin, models.Model):
    """A client-initiated request to move a ContentItem's date."""

    content_item = models.ForeignKey(
        ContentItem, on_delete=models.CASCADE, related_name="date_change_requests"
    )
    requested_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    requested_by_name = models.CharField(max_length=200, blank=True)

    current_date = models.DateField()
    requested_date = models.DateField()
    reason = models.TextField(blank=True)

    status = models.CharField(
        max_length=16, choices=REQUEST_STATUSES, default="pending"
    )

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    declined_at = models.DateTimeField(null=True, blank=True, editable=False)
    decision_comment = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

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
        "client.Client", on_delete=models.PROTECT, related_name="performance_reports"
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


class StaticDesignBrief(StatusTimestampMixin, models.Model):
    """Mariel's task surface."""

    parent_concept = models.ForeignKey(
        Concept,
        on_delete=models.PROTECT,
        related_name="design_briefs",
        null=True,
        blank=True,  # null allowed for manual ad/print briefs
    )
    client = models.ForeignKey("client.Client", on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    deliverable_spec = models.TextField()
    direction = models.TextField()

    due_date = models.DateField()
    deploy_date = models.DateField(
        null=True, blank=True
    )  # tied to ContentItem.scheduled_at

    assigned_to = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_design_briefs",
    )
    requester = models.ForeignKey(
        "users.User",
        on_delete=models.PROTECT,
        related_name="requested_design_briefs",
    )

    status = models.CharField(max_length=16, choices=BRIEF_STATUSES, default="queued")

    queued_at = models.DateTimeField(auto_now_add=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    review_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)

    final_asset_url = models.URLField(blank=True)
    revision_history = models.JSONField(default=list)  # list of {at, by, comment}

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_date"]
        indexes = [
            models.Index(fields=["status", "assigned_to"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.client.name} ({self.status})"


class ClientFeed(models.Model):
    """Surface for the portal 'From LFB' stream — captures client-visible events."""

    client = models.ForeignKey(
        "client.Client", on_delete=models.CASCADE, related_name="feed_entries"
    )
    event_type = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)

    related_object_id = models.IntegerField(null=True, blank=True)
    related_object_type = models.CharField(max_length=64, blank=True)

    is_read = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "is_read"]),
        ]

    def __str__(self):
        return f"[{self.event_type}] {self.title}"
