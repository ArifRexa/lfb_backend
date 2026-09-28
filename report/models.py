import datetime

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone

from app.utils.mixins.models import ModelMixin
from user.constants import UserRoleChoices


class WeeklyStatusReport(ModelMixin):
    start_date = models.DateField()
    end_date = models.DateField()

    generated_on = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=255,
        default="pending",
        choices=(
            ("pending", "Pending Approval"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ),
    )
    contributing_factors = models.JSONField(default=dict, blank=True)

    @staticmethod
    def generate_weekly_status_report(
        start_date: datetime.date | None = None, end_date: datetime.date | None = None
    ) -> "WeeklyStatusReport":
        from report.services.weekly_report_generation import create_weekly_status_report

        weekly_status_report = WeeklyStatusReport(
            start_date=start_date, end_date=end_date
        )

        return create_weekly_status_report(weekly_status_report, start_date, end_date)


class WeeklyStatusReportItem(ModelMixin):
    report = models.ForeignKey(
        "report.WeeklyStatusReport", on_delete=models.CASCADE, related_name="items"
    )
    task = models.ForeignKey(
        "project.task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    comment = models.TextField(default="")
    client = models.ForeignKey("user.ClientUser", on_delete=models.CASCADE)
    section = models.CharField(
        max_length=255,
        choices=(
            ("moved", "Moved this Week"),
            ("client_awaiting", "Waiting on Client"),
            ("up_next", "Up Next"),
            ("blocked", "Blocked"),
        ),
    )

    action_performed_on = models.DateTimeField(null=True, blank=True)

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField(null=True, blank=True)

    content_object = GenericForeignKey("content_type", "object_id")
