from django.db import models
from app.utils.mixins.models import NameModelMixin
from django.conf import settings
from activity_log.constants import ActivityType


class ActivityLog(NameModelMixin):

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )

    activity_type = models.CharField(
        max_length=50,
        choices=ActivityType,
    )

    message = models.TextField()

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return self.message