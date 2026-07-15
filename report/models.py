from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone

from app.utils.mixins.models import ModelMixin
from user.constants import UserRoleChoices


# Create your models here.
class WeeklyStatusReport(ModelMixin):
    _old_status = ""

    class WeeklyStatusReportStatusChoices(models.TextChoices):
        DRAFT = "draft", "Draft"
        UNDER_REVIEW = "under_review", "Under Review"
        FINALIZED = "finalized", "Finalized"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    report_date = models.DateField(default=timezone.now)

    status = models.CharField(
        max_length=255,
        choices=WeeklyStatusReportStatusChoices.choices,
        default=WeeklyStatusReportStatusChoices.DRAFT,
    )

    draft_at = models.DateTimeField(null=True, blank=True, default=timezone.now)
    under_review_at = models.DateTimeField(null=True, blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True)

    pulse_headline = models.TextField(blank=True, default="")
    pulse_moved = models.TextField(blank=True, default="")
    pulse_ahead = models.TextField(blank=True, default="")
    pulse_callout = models.TextField(blank=True, default="")
    pulse_close = models.TextField(blank=True, default="")

    auto_moved_data = models.JSONField(default=dict, blank=True, null=True)
    auto_ahead_data = models.JSONField(default=dict, blank=True, null=True)

    def clean_status(self, value):
        if self._old_status != value and not getattr(self, f"{value}_at"):
            setattr(self, f"{self.status}_at", timezone.now())
        return value


class WeeklyStatusReportSection(ModelMixin):
    class ReviewStatusChoices(models.TextChoices):
        PENDING = "pending", "Pending"
        REVIEWED = "reviewed", "Reviewed"
        SKIPPED = "skipped", "Skipped"

    _old_status = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    report = models.ForeignKey(
        WeeklyStatusReport, on_delete=models.CASCADE, related_name="sections"
    )
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, related_name="children", null=True, blank=True
    )
    name = models.CharField(
        max_length=255,
        help_text="CLIENT / HBS_STORE / WAREHOUSE / WEBSITE / SOCIAL / LFB_INTERNAL",
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="sections",
        null=True,
        blank=True,
        limit_choices_to={
            "role__in": [
                UserRoleChoices.CLIENT,
                UserRoleChoices.COMPANY_ADMIN,
                UserRoleChoices.COMPANY_MANAGER,
            ]
        },
    )
    display_order = models.PositiveIntegerField(default=0)
    auto_content = models.JSONField(default=dict, blank=True, null=True)
    human_notes = models.TextField(blank=True, default="")

    reviewed_by = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="section_reviews",
        null=True,
        blank=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=ReviewStatusChoices.choices,
        default=ReviewStatusChoices.PENDING,
        help_text="status of the review",
    )


class WeeklyStatusReportItem(ModelMixin):
    section = models.ForeignKey(
        WeeklyStatusReportSection, on_delete=models.CASCADE, related_name="items"
    )
    details = models.TextField(blank=True, default="")
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    object_status = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text='status of the object, e.g. "active", "inactive", "pending", "completed", "failed"',
    )
    is_priority = models.BooleanField(default=False)
    is_auto = models.BooleanField(
        default=False,
        help_text="True if Scout generated this, False if human-added this item",
    )
    human_notes = models.TextField(blank=True, default="")
    has_gap = models.BooleanField(
        default=False,
        help_text="rue if this item triggered a gap badge",
    )
    gap_type = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="type of gap, e.g. 'no_response', 'no_update', 'no_action'",
    )
    deadline = models.DateField(null=True, blank=True)
    last_activity = models.DateTimeField(
        null=True, blank=True, help_text="last activity date and time of the object"
    )
