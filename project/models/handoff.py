"""
HandoffChecklist — cross-functional readiness checks between teams.

Tracks whether work is ready to move from one stage to another
(e.g., sales → project management, merch → production, production → shipping).
"""

from django.db import models

from app.utils.mixins.models import ModelMixin


class HandoffChecklist(ModelMixin):
    """Cross-functional readiness check between teams."""

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        related_name="handoffs",
    )

    from_stage = models.CharField(
        max_length=50,
        help_text="Stage handing off from (e.g., sales, project_management, merch, production, shipping)",
    )
    to_stage = models.CharField(
        max_length=50,
        help_text="Stage handing off to",
    )

    status = models.CharField(
        max_length=20,
        default="pending",
        help_text="pending, ready, or blocked",
    )

    # Checklist items stored as JSON for flexibility
    # Each item: {"name": "Proof approved", "required": true, "completed": false, "note": ""}
    checklist = models.JSONField(default=list)

    # Auto-populated by readiness check
    missing_items = models.JSONField(default=list)

    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="completed_handoffs",
    )

    notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Handoff: {self.from_stage} → {self.to_stage} ({self.status})"
