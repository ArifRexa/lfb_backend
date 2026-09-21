"""
Opportunity model — pre-proposal intake.

Tracks business opportunities before they become proposals or projects.
Status flow: NEW → QUALIFIED → PROPOSAL_REQUESTED → CONVERTED / LOST / ARCHIVED
"""

from django.db import models

from app.utils.mixins.models import CodeModelMixin
from project.constants import (
    OpportunityStatusChoices,
    OpportunityTypeChoices,
    UrgencyChoices,
)


class Opportunity(CodeModelMixin):
    """
    Pre-proposal intake record — tracks a business opportunity before it
    becomes a formal proposal or project.
    """

    code_prefix = "OPP"

    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="opportunities",
        help_text="Primary client this opportunity belongs to",
    )

    subsidiary = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subsidiary_opportunities",
        help_text="Subsidiary / location contact (optional)",
    )

    # Core intake fields
    title = models.CharField(max_length=500)
    opportunity_type = models.CharField(
        max_length=100,
        choices=OpportunityTypeChoices.choices,
        default=OpportunityTypeChoices.OTHER,
    )
    vertical = models.CharField(
        max_length=200,
        blank=True,
        help_text="Business vertical (e.g. retail, restaurant, healthcare)",
    )
    scope_summary = models.TextField(
        blank=True,
        help_text="Brief description of what the client wants",
    )
    estimated_budget = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    target_date = models.DateField(
        null=True,
        blank=True,
        help_text="Client's desired delivery/completion date",
    )
    urgency = models.CharField(
        max_length=20,
        choices=UrgencyChoices.choices,
        default=UrgencyChoices.NORMAL,
    )
    source = models.CharField(
        max_length=100,
        blank=True,
        help_text="How this opportunity came in: referral, email, website, etc.",
    )

    # Stakeholders
    assigned_pm = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pm_opportunities",
        help_text="PM assigned automatically when opportunity intake is completed",
    )
    stakeholders = models.ManyToManyField(
        "user.User",
        blank=True,
        related_name="stakeholder_opportunities",
        help_text="Internal team members with visibility into this opportunity",
    )

    # Classification flags
    is_net_new = models.BooleanField(
        default=True,
        help_text="True = new work; False = reorder, revision, or expansion",
    )
    needs_proposal = models.BooleanField(
        default=True,
        help_text="True = formal proposal required before project creation",
    )

    # Status
    status = models.CharField(
        max_length=30,
        choices=OpportunityStatusChoices.choices,
        default=OpportunityStatusChoices.NEW,
    )

    # Linked objects — set after conversion
    proposal = models.ForeignKey(
        "project.ProjectProposal",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opportunities",
        help_text="Proposal created from this opportunity",
    )
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opportunities",
        help_text="Project created from this opportunity (fast-path conversion)",
    )

    notes = models.TextField(blank=True)

    # Throttle Iteration 2 — pipeline / intake enrichment
    estimated_project_hours = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Rough total hours if this opportunity converts",
    )
    fireflies_meetings = models.ManyToManyField(
        "integration.FirefliesMeeting",
        blank=True,
        related_name="opportunities",
        help_text="Meetings linked as context for this opportunity",
    )
    context_document = models.TextField(
        blank=True,
        help_text="Raw markdown/Fireflies input Bravo digested",
    )
    intake_answers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured follow-up Q&A from conversational intake",
    )

    class Meta:
        verbose_name = "Opportunity"
        verbose_name_plural = "Opportunities"
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["client", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            from project.services.opportunity_routing import resolve_opportunity_pm

            if self.opportunity_type == "merch":
                self.opportunity_type = OpportunityTypeChoices.MERCHANDISE
            self.assigned_pm = resolve_opportunity_pm(self.opportunity_type)
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"OPP-{self.code} — {self.title[:50]}"
