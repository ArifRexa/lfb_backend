"""
ProposalVersion model — immutable versioned snapshots of a proposal.

Rule: never overwrite an existing version; always create a new one.
"""

from django.db import models

from app.utils.mixins.models import ModelMixin
from project.constants import ProposalVersionStatusChoices


class ProposalVersion(ModelMixin):
    """
    A versioned snapshot of a ProjectProposal.

    Each time a proposal is revised, a new ProposalVersion is created.
    Older versions are never modified — they are the audit trail.
    """

    proposal = models.ForeignKey(
        "project.ProjectProposal",
        on_delete=models.CASCADE,
        related_name="versions",
    )

    version_number = models.PositiveIntegerField(
        help_text="Monotonically increasing version number (1, 2, 3 …)"
    )

    # Snapshot of proposal state at this version
    line_items = models.JSONField(
        default=list,
        blank=True,
        help_text="Products, quantities, and pricing at the time of this version",
    )
    est_price = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Estimated price for this version of the proposal",
    )
    est_delivery_date = models.DateField(
        null=True,
        blank=True,
        help_text="Estimated delivery date for this version",
    )
    scope_notes = models.TextField(
        blank=True,
        help_text="Scope description and any additional notes for this version",
    )

    # --- Full proposal document fields ---
    proposal_title = models.CharField(
        max_length=500,
        blank=True,
        help_text="Document title (e.g. 'MSHB - New Brand Development')",
    )
    intro_letter = models.TextField(
        blank=True,
        help_text="Personalized opening letter for the proposal",
    )
    opportunity_summary = models.TextField(
        blank=True,
        help_text="What the client needs and why",
    )
    approach = models.TextField(
        blank=True,
        help_text="Strategy / methodology narrative",
    )
    objectives = models.JSONField(
        default=list,
        blank=True,
        help_text='List of objectives, e.g. ["Modernize brand", "Create identity system"]',
    )
    phases = models.JSONField(
        default=list,
        blank=True,
        help_text='Phased scope of work, e.g. [{"name": "Naming", "description": "...", "includes": [...], "deliverables": [...], "price": 25000}]',
    )
    timeline_summary = models.TextField(
        blank=True,
        help_text="Duration, cadence, revision rounds narrative",
    )
    timeline_weeks = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Total estimated weeks for the project",
    )
    revision_rounds = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Number of included revision rounds",
    )
    fee_schedule = models.JSONField(
        default=list,
        blank=True,
        help_text='Payment milestones, e.g. [{"milestone": "Kickoff", "percent": 40, "amount": 44000}]',
    )
    terms = models.TextField(
        blank=True,
        help_text="Legal terms, assumptions, scope limits",
    )
    hourly_rate = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Hourly rate for out-of-scope work",
    )

    # Change tracking
    change_summary = models.TextField(
        blank=True,
        help_text="What changed from the previous version",
    )
    change_reason = models.CharField(
        max_length=500,
        blank=True,
        help_text="Why this version was created (client feedback, pricing update, etc.)",
    )
    requested_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_proposal_versions",
        help_text="Who requested this revision",
    )

    status = models.CharField(
        max_length=20,
        choices=ProposalVersionStatusChoices.choices,
        default=ProposalVersionStatusChoices.DRAFT,
    )

    # Linked products/items
    products = models.ManyToManyField(
        "inventory.Product",
        blank=True,
        related_name="proposal_versions",
        help_text="Products referenced in this version",
    )

    class Meta:
        unique_together = ["proposal", "version_number"]
        ordering = ["-version_number"]
        indexes = [
            models.Index(fields=["proposal", "-version_number"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def __str__(self):
        return f"Proposal {self.proposal_id} v{self.version_number} ({self.status})"
