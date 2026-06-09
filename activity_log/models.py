from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models

from activity_log.constants import ActivityType
from app.utils.mixins.models import ModelMixin


class ActivityLog(ModelMixin):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="activities",
    )

    activity_type = models.CharField(
        max_length=50,
        choices=ActivityType.choices,
    )

    message = models.TextField()

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
    )

    object_id = models.PositiveBigIntegerField()

    content_object = GenericForeignKey(
        "content_type",
        "object_id",
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(
                fields=["content_type", "object_id"],
            ),
            models.Index(
                fields=["created_at"],
            ),
            models.Index(
                fields=["activity_type"],
            ),
        ]

    def __str__(self):
        return self.message
