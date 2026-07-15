from django.db import models


class WeeklyStatusReportStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    UNDER_REVIEW = "under_review", "Under Review"
    FINALIZED = "finalized", "Finalized"
