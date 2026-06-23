from django.db import models

from app.utils.mixins.models import ModelMixin
from integration.models.gmail import GmailEmail
from project.models import Project


class ExtractionFeedback(ModelMixin):
    """
    Tracks per-email extraction quality: how many action items were
    extracted vs accepted vs rejected. Aggregated by sender_domain to
    adjust future confidence thresholds.
    """

    email = models.OneToOneField(
        GmailEmail,
        on_delete=models.CASCADE,
        related_name="extraction_feedback",
    )
    sender_email = models.CharField(max_length=255, db_index=True)
    sender_domain = models.CharField(max_length=255, db_index=True)
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="extraction_feedback",
    )
    total_items_extracted = models.PositiveIntegerField(default=0)
    items_accepted = models.PositiveIntegerField(default=0)
    items_rejected = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "integration_extraction_feedback"
        indexes = [
            models.Index(fields=["sender_domain"]),
            models.Index(fields=["sender_email"]),
        ]

    def __str__(self):
        return f"ExtractionFeedback({self.sender_email}, {self.items_accepted}A/{self.items_rejected}R)"

    @property
    def acceptance_rate(self):
        total = self.items_accepted + self.items_rejected
        if total == 0:
            return None
        return self.items_accepted / total
