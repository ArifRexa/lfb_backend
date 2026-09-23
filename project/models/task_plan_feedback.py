"""
TaskPlanFeedback — PM edits to AI-generated task plans.

One record per task per plan review session. Shared review_session_id
groups all feedback from a single "Confirm Plan" action for later
estimation-engine training.
"""

import uuid

from django.conf import settings
from django.db import models

from app.utils.mixins.models import ModelMixin
from project.constants import TaskPlanFeedbackActionChoices


class TaskPlanFeedback(ModelMixin):
    """
    Records what a PM changed when reviewing an AI-generated task plan.
    One record per task per plan review session.
    Used later to train the estimation engine.
    """

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        related_name="plan_feedback",
    )
    task = models.ForeignKey(
        "project.Task",
        on_delete=models.CASCADE,
        related_name="plan_feedback",
        null=True,
        blank=True,  # null if PM added a task the AI didn't suggest
    )

    action_taken = models.CharField(
        max_length=20, choices=TaskPlanFeedbackActionChoices.choices
    )

    # What the AI originally suggested
    original_hours = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    original_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plan_feedback_original",
    )
    original_position = models.PositiveIntegerField(null=True, blank=True)

    # What the PM changed it to
    edited_hours = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    edited_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plan_feedback_edited",
    )
    edited_position = models.PositiveIntegerField(null=True, blank=True)

    # Why
    reason = models.TextField(blank=True, default="")
    project_type = models.CharField(max_length=50, blank=True, default="")

    # Who + when
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="plan_reviews",
    )
    review_session_id = models.UUIDField(default=uuid.uuid4, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["project", "review_session_id"]),
        ]

    def __str__(self) -> str:
        return (
            f"PlanFeedback project={self.project_id} "
            f"task={self.task_id} action={self.action_taken}"
        )
