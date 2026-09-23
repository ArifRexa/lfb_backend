import re
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import F
from django.utils import timezone

from app.utils.mixins.models import ModelManager, ModelMixin, NameModelMixin
from client.constants import ClientBillingTypeChoices, ClientRevenueTypeChoices
from library.constants import FileTypeChoices
from library.models import Asset
from project.constants import (
    OpportunityTypeChoices,
    ProjectComplexityChoices,
    ProjectProposalStatusChoices,
    ProjectStatusChoices,
    ShippingMethodChoices,
    TaskStatusChoices,
)
from project.models import DecorationMethod, DeliveryMethod, MerchItem, WorkType
from user.constants import UserRoleChoices

USER_MODEL = "user.User"


class ProjectModelManager(ModelManager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(parent__isnull=True)
            .exclude(status=ProjectStatusChoices.ARCHIVED)
        )


class ArchivedProjectModelManager(ModelManager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(parent__isnull=True, status=ProjectStatusChoices.ARCHIVED)
        )


class MerchandiseOrderManager(ProjectModelManager):
    def get_queryset(self):
        return super().get_queryset().filter()


class Project(ModelMixin):
    """
    This is the Project/ProjectRequest/Sub-Project Request model.

    A project is a request for work that needs to be completed. It can have multiple sub-projects and can be assigned to one or more users.
    Client might request for a new feature or enhancement to an existing project- populating `parent` field.
    """

    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        help_text="Request to add new feature to an existing project or revision.",
        related_name="revisions",
        blank=True,
        null=True,
    )
    client = models.ForeignKey(
        USER_MODEL,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=24, null=True, blank=True)
    description = models.TextField(blank=True, default="")
    start_date = models.DateField(blank=True, null=True)
    est_end_date = models.DateField(blank=True, null=True)
    desired_due_date = models.DateField(blank=True, null=True)
    brief = models.TextField(blank=True, default="")
    complexity = models.TextField(
        choices=ProjectComplexityChoices.choices,
        default="",
        blank=True,
    )
    priority = models.IntegerField(
        default=3,
        choices=(
            (1, "Urgent"),
            (2, "High"),
            (3, "Medium"),
            (4, "Low"),
        ),
    )
    status = models.CharField(
        choices=ProjectStatusChoices.choices,
        default=ProjectStatusChoices.PENDING,
        max_length=32,
    )

    pending_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Time when the task is created by the client",
    )
    owner_approved_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Time when the owner marks this task as approved",
    )
    in_progress_at = models.DateTimeField(blank=True, null=True)
    on_hold_at = models.DateTimeField(blank=True, null=True)
    review_at = models.DateTimeField(blank=True, null=True)
    revision_at = models.DateTimeField(blank=True, null=True)
    approved_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    cancelled_at = models.DateTimeField(blank=True, null=True)
    archived_at = models.DateTimeField(blank=True, null=True)
    billable_at = models.DateTimeField(blank=True, null=True)
    billed_at = models.DateTimeField(blank=True, null=True)
    paid_at = models.DateTimeField(blank=True, null=True)

    assignees = models.ManyToManyField(
        to=USER_MODEL, related_name="project_assignees", blank=True
    )

    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="projects",
    )

    delivery_method = models.ForeignKey(
        DeliveryMethod, on_delete=models.SET_NULL, null=True, blank=True
    )

    ship_to_name = models.CharField(max_length=255, blank=True, default="")
    ship_to_address = models.TextField(default="", blank=True)
    ship_to_city = models.CharField(max_length=255, blank=True, default="")
    ship_to_state = models.CharField(max_length=255, blank=True, default="")
    ship_to_zip = models.CharField(max_length=20, blank=True, default="")

    assets = GenericRelation("library.Asset", related_query_name="projects")

    num_allowed_task_revisions = models.PositiveSmallIntegerField(
        default=0, help_text="Number of revisions allowed for this project"
    )

    billing_type = models.CharField(
        max_length=20,
        choices=ClientBillingTypeChoices.choices,
        help_text="billing type",
        default="",
        blank=True,
    )
    billing_amount = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="adhoc/proposal amount",
    )
    revenue_type = models.CharField(
        max_length=20,
        choices=ClientRevenueTypeChoices.choices,
        default="",
        blank=True,
        help_text=(
            "Optional project override for the client's profitability revenue type."
        ),
    )
    billing_cycle_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(28)],
        help_text="Day of the month when the invoice is generated (1-28).",
    )
    last_billing_date = models.DateField(null=True, blank=True)
    next_billing_date = models.DateField(null=True, blank=True)
    latest_invoice = models.ForeignKey(
        "billing.Invoice",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The most recent invoice generated for this project, if any.",
    )
    hourly_rate = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal(0)
    )
    order = models.PositiveIntegerField(
        default=0, help_text="Order of the project in the list"
    )
    objects: ProjectModelManager = ProjectModelManager()

    def generate_code(self):
        latest_for_client = (
            Project.objects.order_by("-code")
            .filter(client=self.client)
            .values("code")
            .first()
        )
        try:
            if latest_for_client:
                latest_client_code = latest_for_client.get("code", 0)
                return int(latest_client_code) + 1
            else:
                # First project for this client
                return 1
        except:
            return 1

    def clean_code(self, value):
        if not value:
            value = self.generate_code()
        return value

    def __str__(self):
        return self.name

    @property
    def has_status_changed(self):
        return self._old_status != self.status

    @property
    def count_used_task_revisions(self):
        return (
            Project.objects.filter(id=self.pk)
            .aggregate(total_revision_count=models.Count("tasks__revisions"))
            .get("total_revision_count", 0)
        )

    @property
    def display_image(self):
        asset = self.assets.filter(file_type=FileTypeChoices.IMAGE).first()
        file = asset.file if asset else None
        if file:
            if file_name := file.name:
                return Asset._meta.get_field("file").storage.url(file_name)

    def on_set_status_archived(self):
        from project.models import Task

        now = timezone.now()
        Task.objects.filter(project_id=self.pk).update(
            status=TaskStatusChoices.ARCHIVED, archived_at=now
        )

    def save(self, *args, **kwargs) -> None:
        if not self.pk:
            if self.client:
                if not self.billing_type:
                    self.billing_type = self.client.billing_type
                if (
                    not self.billing_amount
                    and self.billing_type == ClientBillingTypeChoices.RETAINER
                ):
                    self.billing_amount = self.client.retainer_amount
        instance = super().save(*args, **kwargs)
        if self.has_status_changed and hasattr(self, f"on_set_status_{self.status}"):
            getattr(self, f"on_set_status_{self.status}")()
        return instance


class ProjectMerchItem(models.Model):
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="merch_items"
    )
    merch_item = models.ForeignKey(
        MerchItem, on_delete=models.CASCADE, related_name="+"
    )  # no reverse relation needed
    brand = models.TextField(blank=True, default="")
    sizes = models.TextField(blank=True, default="")
    decoration_method = models.ForeignKey(
        DecorationMethod,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )  # no reverse relation needed


class MerchandiseOrder(Project):
    class Meta:
        proxy = True


class ProjectStatusTracking(ModelMixin):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    old_status = models.CharField(
        choices=ProjectStatusChoices.choices, max_length=32, blank=True, default=""
    )

    new_status = models.CharField(
        choices=ProjectStatusChoices.choices,
        max_length=32,
    )
    comment = models.TextField(blank=True, default="")


class ProjectAsset(ModelMixin):
    """
    Tag a asset with the project.
    Scenario: A client might want to add example of their previous work to the new project request. This model will help track that.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    details = models.TextField(blank=True, default="")


class ProjectProposal(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    project = models.OneToOneField(
        Project,
        on_delete=models.CASCADE,
        related_name="proposal",
        null=True,
        blank=True,
        help_text="Nullable: proposal may exist before project is created (created on Won)",
    )
    client = models.ForeignKey(
        USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposals",
        help_text="Client the proposal is for. Falls back to project.client when linked.",
    )
    title = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Standalone proposal title, e.g. 'SeoulSpice Q3 Merch Program'",
    )
    proposal_type = models.CharField(
        max_length=32,
        choices=OpportunityTypeChoices.choices,
        default=OpportunityTypeChoices.MERCHANDISE,
        help_text="Service category driving pricing strategy + Qwilr template",
    )
    est_price = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal(0),
        help_text="Estimated price for the project",
    )
    est_delivery_date = models.DateField(
        blank=True, null=True, help_text="Estimated delivery date for the project"
    )
    num_allowed_task_revisions = models.PositiveSmallIntegerField(
        default=3, help_text="Number of revisions allowed for tasks in this project"
    )
    url = models.URLField(
        blank=True,
        default="",
        help_text="Manual proposal URL (legacy). For Qwilr, use qwilr_published_url.",
    )

    # Qwilr integration fields
    qwilr_page_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Qwilr API page id (returned on create)",
    )
    qwilr_published_url = models.URLField(
        blank=True,
        default="",
        help_text="Public client-facing Qwilr URL",
    )
    qwilr_template_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Qwilr template id used for this proposal",
    )
    qwilr_version = models.PositiveIntegerField(
        default=0,
        help_text="Increments on every push / re-push to Qwilr",
    )

    # Fireflies transcripts attached to this proposal (sourced from calls).
    fireflies_meetings = models.ManyToManyField(
        "integration.FirefliesMeeting",
        blank=True,
        related_name="proposals",
        help_text="Fireflies meeting(s) that informed this proposal",
    )

    # Follow-up tracking (E7 — aging + bump emails).
    follow_up_count = models.PositiveIntegerField(
        default=0,
        help_text="Number of follow-ups sent after the initial send",
    )
    last_followup_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp of the last follow-up (after SENT / RE_SENT)",
    )

    status = models.CharField(
        max_length=32,
        choices=ProjectProposalStatusChoices.choices,
        default=ProjectProposalStatusChoices.DRAFT,
    )

    # Lifecycle timestamps — one per status (see state machine).
    draft_at = models.DateTimeField(blank=True, null=True)
    in_progress_at = models.DateTimeField(blank=True, null=True)
    ready_at = models.DateTimeField(blank=True, null=True)
    sent_at = models.DateTimeField(blank=True, null=True)
    revision_requested_at = models.DateTimeField(blank=True, null=True)
    revised_at = models.DateTimeField(blank=True, null=True)
    re_sent_at = models.DateTimeField(blank=True, null=True)
    won_at = models.DateTimeField(blank=True, null=True)
    lost_at = models.DateTimeField(blank=True, null=True)
    archived_at = models.DateTimeField(blank=True, null=True)
    # Legacy timestamps (kept for backward compat with pre-2026-04-20 rows).
    pending_at = models.DateTimeField(blank=True, null=True)
    approved_at = models.DateTimeField(blank=True, null=True)
    rejected_at = models.DateTimeField(blank=True, null=True)
    review_at = models.DateTimeField(blank=True, null=True)

    def set_status_timestamps(self):
        timestamp_field = f"{self.status}_at"
        if hasattr(self, timestamp_field):
            current_ts = getattr(self, timestamp_field)
            if not current_ts:
                setattr(self, timestamp_field, timezone.now())

    def clean_status(self, value):
        if value != self.status:
            self.set_status_timestamps()
        return value

    @property
    def effective_client(self):
        """Client for this proposal — direct FK first, fallback to project.client."""
        if self.client_id:
            return self.client
        if self.project_id:
            return self.project.client
        return None

    @property
    def latest_version(self):
        return self.versions.order_by("-version_number").first()

    def on_approved(self):
        # Legacy hook — only runs when APPROVED is set directly (backward compat).
        # New code should drive status transitions through ProposalStateMachine.
        if not self.project_id:
            return
        project = self.project
        project.num_allowed_task_revisions = self.num_allowed_task_revisions
        project.est_end_date = self.est_delivery_date
        project.save(update_fields=["num_allowed_task_revisions", "est_end_date"])

    def save(self, *args: Any, **kwargs: Any):
        super().save(*args, **kwargs)
        if self.pk and self._old_status != self.status:
            if self.status == ProjectProposalStatusChoices.APPROVED:
                self.on_approved()


class ArchivedProject(Project):
    objects: ArchivedProjectModelManager = ArchivedProjectModelManager()

    class Meta:
        proxy = True


class ProjectAdditionalFee(NameModelMixin):
    """
    additional costs outside of PO Item, PO Vendor Service Item that contributes to the project cost- i.e. some service
    charges that had to be paid (i.e. chatgpt/facebook marketing) and/or Shipping Charges (both PO/CO)
    """

    project = models.ForeignKey(
        Project, related_name="additional_fees", on_delete=models.CASCADE
    )
    details = models.TextField(blank=True, default="")
    unit_price = models.DecimalField(max_digits=16, decimal_places=3)
    quantity = models.PositiveSmallIntegerField(default=1)
    amount = models.GeneratedField(
        expression=F("quantity") * F("unit_price"),
        db_persist=True,
        output_field=models.DecimalField(max_digits=16, decimal_places=3),
    )


class ProjectStage(NameModelMixin):
    """
    Ordered client-facing progress step (Scout tracker).

    Dual-purpose: belongs to either a template (blueprint) or a project (live copy).
    Exactly one of `template` / `project` must be set.

    System stages map to ProjectSystemStageChoices; custom ("Added") stages are
    moved by LFB by hand (manual_status / remind_days) and only live on projects.
    """

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="stages",
        help_text="Set when this row is a live stage on a project.",
    )

    is_shown = models.BooleanField(
        default=True,
        help_text="If False, hidden from the client view (staff still see it).",
    )
    ordering = models.PositiveIntegerField(
        default=0,
        help_text="Sequence in the progress bar / stage list.",
    )
    remind_days = models.PositiveSmallIntegerField(
        default=0,
        help_text="Custom stages only: remind owner after N days with no move (0 = don't remind).",
    )
    estimated_at = models.DateField(
        null=True,
        blank=True,
        help_text="Estimated date for this step (Scout dates[key] / Est. …).",
    )
    reached_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the project entered this stage (project stages only).",
    )


class ProjectStageTemplate(NameModelMixin):
    """
    Reusable stage recipe, e.g. "Merch: flags and signage".
    Stage steps live on reverse `stages` via ProjectStage.template.
    """

    description = models.TextField(blank=True, default="")
    work_type = models.ForeignKey(
        WorkType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stage_templates",
        help_text="Optional hint for which work type this template fits.",
    )
    stages = models.ManyToManyField(ProjectStage, related_name="templates", blank=True)
