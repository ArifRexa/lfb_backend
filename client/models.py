import logging
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F
from django.db.models.functions import Cast, Concat
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from app.utils.mixins.models import ModelMixin
from client.constants import (
    OrderStatusChoices,
    ShipmentStatusChoices,
)
from inventory.models import Product
from learning.models import NameModelMixin
from project.constants import TaskStatusChoices
from user.models import Address, User, UserRoleChoices

CLIENT_USER_MODEL = "user.ClientUser"
USER_MODEL = "user.User"

logger = logging.getLogger(__name__)


class Company(NameModelMixin):
    logo = models.ImageField(upload_to="company/logos/", blank=True, null=True)
    phones = ArrayField(models.CharField(max_length=15), blank=True, null=True)
    address = models.TextField(blank=True, default="")
    website = models.URLField(blank=True, null=True)
    email = models.EmailField(unique=True, blank=True, null=True)


class ClientProfile(ModelMixin):
    user = models.OneToOneField(
        CLIENT_USER_MODEL,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        related_name="client_profile",
    )
    company_name = models.CharField(max_length=255, blank=True, default="")
    phones = ArrayField(models.CharField(max_length=15), blank=True, null=True)
    address = models.TextField(blank=True, default="")
    website = models.URLField(blank=True, null=True)
    email = models.EmailField(unique=True, blank=True, null=True)

    # WF16: one-off clients (single-project, no retainer) get a shorter
    # checklist — skip portal activation and brand-kit steps.
    is_one_off = models.BooleanField(default=False)

    # Client Portal Phase 3 — file access governance (spec §3.5).
    # Contract types this client holds. Drives `Asset.can_be_seen_by` —
    # brand-identity contracts unlock source files (AI/EPS/PSD), merch
    # contracts unlock rendered files only (JPEG/PDF/PNG). Defaults empty
    # (merch-only) which is the safest fail-closed baseline. Manually
    # managed by Sophia / Michael until Qwilr integration lands.
    contract_types = ArrayField(
        models.CharField(max_length=32),
        default=list,
        blank=True,
        help_text=(
            "Contract types held by this client. Known values: "
            "'brand_identity', 'merch', 'design'. Empty → merch-only."
        ),
    )


class AdditionalStoreInfo(ModelMixin):
    store_name = models.CharField(max_length=255)
    client = models.OneToOneField(
        USER_MODEL,
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        related_name="additional_store_info",
    )
    last_week_sells_info = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["store_name"]

    def __str__(self):
        return f"{self.store_name} - {self.client.email}"


# WF16 — Client onboarding checklist
# Mirrors the HandoffChecklist JSONField shape (steps with name/completed/note)
# so the frontend + agents can treat both uniformly. One row per ClientProfile;
# seeded by post_save signal on creation.
ONBOARDING_OWNER_ROLES = {
    "sophia": "client_success",
    "jana": "production_lead",
    "michael": "creative_lead",
    "system": "system",
}


def default_onboarding_steps(is_one_off: bool = False):
    """Return the seed list of onboarding steps.

    The first three are auto-completed on create (the record + a primary
    contact + Net 30 default terms exist the moment the profile is saved).
    The remaining five are owner-assigned tasks tracked until done.
    """
    steps = [
        {
            "key": "client_record",
            "label": "Client record created",
            "owner": "system",
            "status": "done",
            "blocking": False,
        },
        {
            "key": "primary_contact",
            "label": "Primary contact added",
            "owner": "system",
            "status": "done",
            "blocking": False,
        },
        {
            "key": "billing_terms",
            "label": "Billing terms set (Net 30 default)",
            "owner": "system",
            "status": "done",
            "blocking": False,
        },
        {
            "key": "billing_address",
            "label": "Billing address collected",
            "owner": "sophia",
            "status": "pending",
            "blocking": True,
        },
        {
            "key": "preferred_vendor",
            "label": "Preferred vendor set",
            "owner": "jana",
            "status": "pending",
            "blocking": False,
        },
        {
            "key": "first_order",
            "label": "First order received",
            "owner": "system",
            "status": "pending",
            "blocking": False,
        },
    ]
    if not is_one_off:
        steps.insert(
            4,
            {
                "key": "brand_kit",
                "label": "Brand kit uploaded",
                "owner": "michael",
                "status": "pending",
                "blocking": False,
            },
        )
        steps.insert(
            5,
            {
                "key": "portal_activated",
                "label": "Client portal activated",
                "owner": "sophia",
                "status": "pending",
                "blocking": False,
            },
        )
    return steps


class OnboardingChecklist(ModelMixin):
    """Per-client onboarding progress. Additive; does not modify ClientProfile."""

    client = models.OneToOneField(
        "client.ClientProfile",
        on_delete=models.CASCADE,
        related_name="onboarding",
    )
    # Each step: {"key": "...", "label": "...", "owner": "sophia|jana|michael|system",
    #             "status": "pending|done", "blocking": bool, "completed_at": iso|null}
    steps = models.JSONField(default=list)
    is_complete = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Onboarding: {self.client.company_name or self.client.user.name} ({'done' if self.is_complete else 'in progress'})"

    def pending_steps(self):
        return [s for s in (self.steps or []) if s.get("status") != "done"]

    def mark_step_done(self, key: str) -> bool:
        """Mark a step by key; return True if changed. Rolls is_complete when all non-blocking/blocking done."""
        changed = False
        for step in self.steps or []:
            if step.get("key") == key and step.get("status") != "done":
                step["status"] = "done"
                step["completed_at"] = timezone.now().isoformat()
                changed = True
                break
        if changed and not self.pending_steps():
            self.is_complete = True
            self.completed_at = timezone.now()
        return changed


# ---------------------------------------------------------------------------
# Client Portal Phase 2 — multi-user tenancy + per-user permissions
# ---------------------------------------------------------------------------
#
# The ClientProfile is the "tenant" (one company / one engagement). Before
# Phase 2 it had exactly one User via the OneToOne — meaning only one person
# per client could log in. The spec requires 4 roles (Owner, Manager,
# Coordinator, Viewer) on the client side, each with customizable per-user
# permissions.
#
# We add ClientMembership rather than breaking the OneToOne:
#
#   - The OneToOne `ClientProfile.user` still exists. That User is the
#     Owner of the tenant.
#   - Additional CLIENT Users (Manager/Coordinator/Viewer) link to the same
#     ClientProfile through a ClientMembership row.
#   - Permission checks go through membership.permissions, not the role
#     alone — roles are defaults, individual permissions can be overridden.
#
# Zero breaking changes to existing queries. `scope_queryset_for_user`
# resolves "which User owns the tenant this caller belongs to" via
# ClientMembership so a Manager sees the same data as the Owner.


class ClientTeamRoleChoices(models.TextChoices):
    OWNER = "owner", "Owner"
    MANAGER = "manager", "Manager"
    COORDINATOR = "coordinator", "Coordinator"
    VIEWER = "viewer", "Viewer"


# Capability keys used across `ClientMembership.permissions` and the
# `require_capability()` gate. Keep this list small — capabilities are
# coarse ("can the user place orders?"), not fine-grained ACLs.
CAPABILITY_KEYS: tuple[str, ...] = (
    "financials",  # view invoices, amounts, payment status
    "approvals",  # approve expenditures, orders, large decisions
    "approve_designs",  # subset of approvals — just design mockups
    "orders",  # place new orders or reorders
    "invite",  # invite teammates to the portal
    "customize",  # change other teammates' permissions
)


# Role defaults per spec §2.1. Apply these on create; each can be toggled
# per-user after the fact.
ROLE_DEFAULT_PERMISSIONS: dict[str, dict[str, bool]] = {
    ClientTeamRoleChoices.OWNER: {
        "financials": True,
        "approvals": True,
        "approve_designs": True,
        "orders": True,
        "invite": True,
        "customize": True,
    },
    ClientTeamRoleChoices.MANAGER: {
        "financials": True,
        "approvals": True,
        "approve_designs": True,
        "orders": True,
        "invite": True,
        "customize": False,
    },
    ClientTeamRoleChoices.COORDINATOR: {
        "financials": False,
        "approvals": False,
        "approve_designs": True,
        "orders": False,
        "invite": False,
        "customize": False,
    },
    ClientTeamRoleChoices.VIEWER: {
        "financials": False,
        "approvals": False,
        "approve_designs": False,
        "orders": False,
        "invite": False,
        "customize": False,
    },
}


def default_permissions_for(role: str) -> dict[str, bool]:
    """Return a fresh copy of the default permission dict for a role."""
    return dict(
        ROLE_DEFAULT_PERMISSIONS.get(
            role, ROLE_DEFAULT_PERMISSIONS[ClientTeamRoleChoices.VIEWER]
        )
    )


class ClientMembership(ModelMixin):
    """Links a CLIENT User to a ClientProfile with a role + permission flags.

    The Owner's membership also exists (seeded at ClientProfile create via
    signal). Teammates get a row each. `unique_together` on (user, client)
    keeps it one membership per person per tenant.
    """

    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="client_memberships",
        limit_choices_to={"role": UserRoleChoices.CLIENT},
    )
    client = models.ForeignKey(
        "client.ClientProfile",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(
        max_length=16,
        choices=ClientTeamRoleChoices.choices,
        default=ClientTeamRoleChoices.VIEWER,
    )
    permissions = models.JSONField(
        default=dict,
        help_text="Per-capability overrides. Missing keys fall back to the role default.",
    )
    invited_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_memberships_invited",
    )

    class Meta:
        unique_together = [("user", "client")]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        label = self.client.company_name or self.client.user.name
        return f"{self.user.name} @ {label} ({self.role})"

    def effective_permissions(self) -> dict[str, bool]:
        """Merge role defaults with per-user overrides. Overrides win."""
        perms = default_permissions_for(self.role)
        if isinstance(self.permissions, dict):
            for key, value in self.permissions.items():
                if key in CAPABILITY_KEYS:
                    perms[key] = bool(value)
        return perms

    def has_capability(self, key: str) -> bool:
        return bool(self.effective_permissions().get(key, False))

    def save(self, *args, **kwargs):
        # Seed role defaults on first save so downstream code sees a
        # populated dict instead of `{}`.
        if not self.permissions:
            self.permissions = default_permissions_for(self.role)
        super().save(*args, **kwargs)


# Questions a lower-tier teammate routes to the billing/orders/approval
# owner when Bravo redirects them. Surfaced to the target on their next
# login, then archived when they respond or dismiss.
class ClientFlaggedQuestion(ModelMixin):
    RESOLVED = "resolved"
    PENDING = "pending"
    DISMISSED = "dismissed"

    STATUS_CHOICES = (
        (PENDING, "Pending"),
        (RESOLVED, "Resolved"),
        (DISMISSED, "Dismissed"),
    )

    client = models.ForeignKey(
        "client.ClientProfile",
        on_delete=models.CASCADE,
        related_name="flagged_questions",
    )
    asked_by = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="flagged_questions_sent",
    )
    target = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="flagged_questions_received",
        help_text="The teammate Bravo routed the question to.",
    )
    question = models.TextField()
    capability = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Which capability the asker lacked (e.g. 'financials').",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=PENDING,
    )
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["target", "status"]),
            models.Index(fields=["client", "status"]),
        ]

    def __str__(self) -> str:
        preview = (self.question or "")[:40]
        return f"flag(asked_by={self.asked_by_id} → {self.target_id}): {preview}"


class BrandKit(NameModelMixin):
    user = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT, "superior": None},
        related_name="brand_kits",
        help_text="Primary Client User.",
    )
    tone = models.CharField(
        choices=(
            ("professional", "Professional"),
            ("friendly", "Friendly"),
            ("playful", "Playful"),
            ("funny", "Funny"),
            ("serious", "Serious"),
            ("creative", "Creative"),
        ),
        max_length=24,
    )
    design_style = models.CharField(
        choices=(
            ("minimalist", "Minimalist"),
            ("modern", "Modern"),
            ("classic", "Classic"),
            ("bold", "Bold"),
            ("elegant", "Elegant"),
        ),
        max_length=24,
    )
    colors = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        help_text="""{
            "primary": ["#FFFFFF"],
            "secondary": ["#000000"],
            "accent": ["#000000"],
            "background": ["#000000"],
        }""",
    )
    typography = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        help_text="""{
            "heading": {
                "h1": {
                    "fontFamily": "Inter",
                    "fontWeight": 700,
                    "fontSize": 48,
                    "lineHeight": 56,
                    "letterSpacing": -0.02,
                    "paragraphSpacing": 0,
                    "textCase": "none",
                    "textDecoration": "none",
                }
            },
            "body": {
                "p1": {
                    "fontFamily": "Inter",
                    "fontWeight": 400,
                    "fontSize": 16,
                    "lineHeight": 24,
                    "letterSpacing": 0.01,
                    "paragraphSpacing": 8,
                    "textCase": "none",
                    "textDecoration": "none",
                }
            },
        }""",
    )


class Order(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    client = models.ForeignKey(
        CLIENT_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_orders",
        null=True,
        blank=True,
        help_text="if order has project, `client` is taken from project",
    )
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        related_name="customer_orders",
        null=True,
        blank=True,
        help_text="Project this order is associated with",
    )

    task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        related_name="customer_orders",
        null=True,
        blank=True,
        help_text="Task this order is associated with. sets the customer_order field for task",
    )

    source_email = models.ForeignKey(
        "integration.GmailEmail",
        on_delete=models.SET_NULL,
        related_name="created_orders",
        null=True,
        blank=True,
        help_text="Email that triggered the creation of this order (for AI-generated orders)",
    )
    source_fireflies = models.ForeignKey(
        "integration.FirefliesMeeting",
        on_delete=models.SET_NULL,
        related_name="created_orders",
        null=True,
        blank=True,
        help_text="Fireflies transcript that triggered the creation of this order",
    )
    source_slack_message = models.ForeignKey(
        "integration.SlackMessage",
        on_delete=models.SET_NULL,
        related_name="created_orders",
        null=True,
        blank=True,
        help_text="Slack message that triggered the creation of this order",
    )
    status = models.CharField(
        max_length=32,
        choices=OrderStatusChoices.choices,
        default=OrderStatusChoices.PENDING,
    )

    desired_delivery_date = models.DateField(null=True, blank=True)

    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_delivery_at = models.DateTimeField(null=True, blank=True, editable=False)
    po_received_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)
    billed_at = models.DateTimeField(null=True, blank=True, editable=False)
    paid_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)

    staffs = models.ManyToManyField(
        to=USER_MODEL, blank=True, related_name="assigned_customer_orders"
    )

    # AI processing metadata
    is_ai_generated = models.BooleanField(
        default=False,
        help_text="Whether this order was created by AI agent from email",
    )
    ai_processing_notes = models.JSONField(
        default=dict,
        blank=True,
        help_text="""AI agent's extraction metadata including:
        - source_email_id: ID of the email this order was extracted from
        - confidence: high/medium/low extraction confidence
        - extraction_summary: Brief summary of what was extracted
        - ambiguities: List of uncertainties or issues during extraction
        - matched_products: List of product matches with email mentions
        """,
    )
    # code = models.BigIntegerField(
    #     unique=True, editable=False, null=True, blank=True, help_text="CO ID"
    # )
    # Example: id=1 -> CO-001
    code = models.GeneratedField(
        expression=Concat(
            models.Value("CO-"),
            models.Func(
                Cast(F("id"), output_field=models.CharField()),
                models.Value(3),
                models.Value("0"),
                function="LPAD",
                output_field=models.CharField(),
            ),
        ),
        output_field=models.CharField(max_length=24),
        db_persist=True,
    )

    tagged_tasks = GenericRelation(
        "project.TaskTaggedObject",
        content_type_field="content_type",
        object_id_field="object_id",
    )
    ship_to_address = models.ForeignKey(
        "user.Address",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    billing_address = models.ForeignKey(
        "user.Address",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    order_date = models.DateField(null=True, blank=True)

    # def generate_code(self) -> int:
    #     latest_code = (
    #         Order.objects.aggregate(max_code=models.Max("code")).get("max_code") or 0
    #     )
    #     return latest_code + 1

    # def clean_code(self, value):
    #     if not value:
    #         return self.generate_code()
    #     return value

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    def clean_task(self, value):
        if value:
            self.task = value
            self.project = value.project
            self.client = value.project.client
        return value

        #! keep the below code. we might have to restore that again
        # def on_set_status_delivered(self):
        #     # create accounting task to generate invoice once order is completed
        #     assign_to_user = User.objects.filter(
        #         role=UserRoleChoices.PROJECT_MANAGER, is_active=True
        #     ).first()
        #     task = Task.objects.create(
        #         project=self.project,
        #         name="Generate Invoice",
        #         description=f"Generate invoice for completed Order: {self.pk}.",
        #         status=TaskStatusChoices.PENDING,
        #         assignee=assign_to_user,
        #     )
        #     TaskTaggedObject.objects.create(
        #         name=f"Order: {self.code}",
        #         task=task,
        #         content_object=self,
        #     )
        # raise ValidationError("Client is required.")

    def can_activate(self):
        """
        CO can move from Draft (pending) to Active (confirmed) only when
        ALL Blocking Badges are resolved.
        """
        from ai_agents.services.badge_rules import BadgeRulesEngine

        return not BadgeRulesEngine().has_blocking_badges(self)

    def activate(self):
        """Move CO from Draft (pending) to Active (confirmed) if all badges cleared."""
        if self.status != OrderStatusChoices.PENDING:
            raise ValidationError("Only pending (Draft) orders can be activated.")
        if not self.can_activate():
            raise ValidationError(
                "Cannot activate CO: unresolved blocking badges must be cleared first."
            )
        self.status = OrderStatusChoices.CONFIRMED
        self.save(update_fields=["status", "confirmed_at"])

    def on_set_status_delivered(self):
        from project.models import Task
        from project.models.task import TaskTaggedObject

        # create accounting task to generate invoice once order is completed
        assign_to_user = User.objects.filter(
            role=UserRoleChoices.PROJECT_MANAGER, is_active=True
        ).first()
        task = Task.objects.create(
            project=self.project,
            name="Generate Invoice",
            description=f"Generate invoice for completed Order: {self.pk}.",
            status=TaskStatusChoices.PENDING,
            assignee=assign_to_user,
        )
        TaskTaggedObject.objects.create(
            name=f"Order: {self.code}",
            task=task,
            content_object=self,
        )


class OrderItem(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(
        "inventory.Product", on_delete=models.CASCADE, related_name="co_items"
    )
    unit_price = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="rate the customer pays per unit",
    )
    quantity = models.PositiveIntegerField()
    delivered_quantity = models.PositiveIntegerField(default=0, blank=True)
    color = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=32,
        choices=OrderStatusChoices.choices,
        default=OrderStatusChoices.PENDING,
    )
    status_description = models.TextField(
        blank=True,
        default="",
        help_text="Additional details about the current status of the order item",
    )
    unit_cost = models.DecimalField(
        blank=True,
        null=True,
        decimal_places=2,
        max_digits=16,
        help_text="Cost per unit of the product LFB pays",
    )
    pending_at = models.DateTimeField(auto_now_add=True, editable=False)
    confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_progress_at = models.DateTimeField(null=True, blank=True, editable=False)
    incomplete_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_delivery_at = models.DateTimeField(null=True, blank=True, editable=False)
    billed_at = models.DateTimeField(null=True, blank=True, editable=False)
    paid_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)
    returned_at = models.DateTimeField(null=True, blank=True, editable=False)

    # class Meta:
    #     constraints = [
    #         constraints.UniqueConstraint(
    #             fields=["product", "order", "color"],
    #             name="unique_color_variant_for_customer_order_item",
    #         )
    #     ]

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value


class Shipment(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
        help_text="Task this shipment is associated with. sets the shipment field for task",
    )

    tracking_number = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
        help_text="Tracking number from shipping carrier",
    )
    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name="shipments", null=True, blank=True
    )
    order_date = models.DateField(null=True, blank=True, default=timezone.now)
    status = models.CharField(
        max_length=32,
        choices=ShipmentStatusChoices.choices,
        default=ShipmentStatusChoices.PENDING,
    )
    client = models.ForeignKey(
        CLIENT_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shipments",
        null=True,
        help_text="if shipment has order, `client` is taken from order",
        blank=True,
    )
    ship_from_address = models.ForeignKey(
        Address,
        on_delete=models.SET_NULL,
        null=True,
        related_name="shipments_from",
        blank=True,
    )
    ship_to_address = models.ForeignKey(
        Address,
        on_delete=models.SET_NULL,
        null=True,
        related_name="shipments_to",
        blank=True,
    )
    return_to_address = models.ForeignKey(
        Address,
        on_delete=models.SET_NULL,
        null=True,
        related_name="return_shipments",
        blank=True,
    )
    status_description = models.TextField(
        blank=True,
        default="",
        help_text="Additional details about the current status of the shipment",
    )
    recipient = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Recipient name imported from ShipStation CSV",
    )

    pending_at = models.DateTimeField(
        auto_now_add=True,
        editable=False,
        null=True,
        blank=True,
    )
    placed_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When the shipment was placed with the carrier/integration",
    )
    accepted_at = models.DateTimeField(null=True, blank=True, editable=False)
    in_transit_at = models.DateTimeField(null=True, blank=True, editable=False)
    out_for_delivery_at = models.DateTimeField(null=True, blank=True, editable=False)
    delivered_at = models.DateTimeField(null=True, blank=True, editable=False)
    returned_at = models.DateTimeField(null=True, blank=True, editable=False)

    ship_via = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Shipping carrier or method (e.g. FedEx, UPS, USPS, DHL)",
    )
    service = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Shipment service imported from ShipStation CSV",
    )
    zone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Shipment zone imported from ShipStation CSV",
    )

    # ShipStation integration fields
    is_shipstation_order = models.BooleanField(
        default=False,
        help_text="Whether this shipment has been placed with ShipStation",
    )
    shipstation_shipment_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="ShipStation's unique identifier for this shipment",
    )
    shipstation_sales_order_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="ShipStation sales order ID returned when the shipment is created",
    )

    subtotal = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=Decimal(0),
    )
    tax_amount = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=Decimal(0),
    )
    amount = models.GeneratedField(
        expression=F("subtotal") + F("tax_amount"),
        output_field=models.DecimalField(max_digits=16, decimal_places=2),
        db_persist=True,
    )
    shipping_amount = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=Decimal(0),
    )

    code = models.GeneratedField(
        expression=models.Func(
            Cast(F("id"), output_field=models.CharField()),
            models.Value(3),
            models.Value("0"),
            function="LPAD",
            output_field=models.CharField(),
        ),
        output_field=models.CharField(max_length=24),
        db_persist=True,
    )

    due_date = models.DateField(null=True, blank=True)

    shipstation_data = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        help_text="ShipStation data for this shipment, i.e. addresses validation",
    )
    packages = ArrayField(
        models.JSONField(),
        blank=True,
        default=list,
        help_text=(
            "Shipment packages sent to ShipStation. Each entry supports "
            "weight.value, weight.unit, and optional dimensions "
            "(length, width, height, unit)."
        ),
    )

    def clean_client(self, value):
        if self.order:
            return self.order.client
        return value

    # def clean_status(self, value):
    #     if self.status != self._old_status and not getattr(self, f"{value}_at", None):
    #         setattr(self, f"{value}_at", timezone.now())
    #     return value

    # def on_status_placed(self):
    #     logger.info(
    #         f"Shipment {self.pk} status changed to placed. Initiating ShipStation integration..."
    #     )

    #     # Set the flag to indicate this shipment is handled by ShipStation
    #     if not self.is_shipstation_order:
    #         self.is_shipstation_order = True
    #         # Use update() to bypass save() and avoid triggering status hooks
    #         Shipment.objects.filter(pk=self.pk).update(is_shipstation_order=True)
    #         # Update the instance attribute to reflect the change
    #         # (already set above, but keeping for clarity)

    #     try:
    #         # Format the shipment data for ShipStation
    #         shipment_data = format_shipment_for_shipstation(self)

    #         # Print the request body before sending to API
    #         import json

    #         logger.info(
    #             f"Sending shipment data to ShipStation API for shipment {self.pk}:"
    #         )
    #         logger.info(json.dumps({"shipments": [shipment_data]}, indent=2))

    #         # Call the ShipStation API to create the shipment
    #         response = create_shipstation_shipment(shipment_data)

    #         if response:
    #             # Store the ShipStation shipment ID if available in response
    #             if isinstance(response, dict) and "shipments" in response:
    #                 shipstation_shipment = (
    #                     response["shipments"][0] if response["shipments"] else None
    #                 )
    #                 if shipstation_shipment and "shipment_id" in shipstation_shipment:
    #                     # Use update() to bypass save() and avoid triggering status hooks
    #                     Shipment.objects.filter(pk=self.pk).update(
    #                         shipstation_shipment_id=shipstation_shipment["shipment_id"]
    #                     )
    #                     self.shipstation_shipment_id = shipstation_shipment[
    #                         "shipment_id"
    #                     ]

    #             # Print the success response
    #             logger.info(
    #                 f"Success response from ShipStation API for shipment {self.pk}:"
    #             )
    #             logger.info(json.dumps(response, indent=2))
    #             logger.info(
    #                 f"Successfully placed shipment {self.pk} with ShipStation, ID: {self.shipstation_shipment_id}"
    #             )
    #         else:
    #             logger.error(f"Failed to place shipment {self.pk} with ShipStation")

    #     except Exception as e:
    #         logger.error(f"Error placing shipment {self.pk} with ShipStation: {str(e)}")

    def save(self, *args, **kwargs):
        status_changed = self.pk and self.status != self._old_status

        super().save(*args, **kwargs)

        if status_changed:
            # set timestamp if missing
            ts_field = f"{self.status}_at"
            if hasattr(self, ts_field) and not getattr(self, ts_field):
                setattr(self, ts_field, timezone.now())
                super().save(update_fields=[ts_field])

            # trigger status hook
            handler = f"on_status_{self.status}"
            if hasattr(self, handler):
                getattr(self, handler)()

            self._old_status = self.status


class ShipmentItem(ModelMixin):
    shipment = models.ForeignKey(
        Shipment, on_delete=models.CASCADE, related_name="items"
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="shipment_items"
    )
    color = models.CharField(max_length=255, blank=True, default="")
    client_order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.CASCADE,
        related_name="shipment_items",
        null=True,
        blank=True,
    )
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(
        max_digits=20, decimal_places=2, null=True, blank=True
    )
    amount = models.GeneratedField(
        expression=F("unit_price") * F("quantity"),
        output_field=models.DecimalField(max_digits=10, decimal_places=2),
        db_persist=True,
    )


class RestockSuggestion(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    class RestockSuggestionStatusChoices(models.TextChoices):
        PENDING = "pending", "Pending"
        EMAIL_SENT = "email_sent", "Email Sent"
        REVIEW = "review", "Review Requested"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        # APPROVED_WITH_EDITS = "approved_with_edits", "Approved with Edits"

    client = models.ForeignKey(
        "user.User", on_delete=models.CASCADE, related_name="restock_suggestions"
    )
    status = models.CharField(
        max_length=32,
        choices=RestockSuggestionStatusChoices.choices,
        default=RestockSuggestionStatusChoices.PENDING,
    )

    pending_at = models.DateTimeField(auto_now_add=True)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    # approved_with_edits_at = models.DateTimeField(null=True, blank=True)

    customer_order = models.ForeignKey(
        "client.Order",
        on_delete=models.CASCADE,
        related_name="+",
        null=True,
        blank=True,
        help_text="Customer order created from this restock suggestion",
    )
    items = models.JSONField(
        default=list,
        help_text="""[
            {   
                "toast_product_identifier": "...",
                "product_id": "...", # has precedence over toast_product_identifier, if both are provided, product_id will be used. Not Required
                "quantity_sold": "...",
                "quantity_suggested": "...", # quantity to restock
                "quantity_accepted": "...", # quantity accepted by the client
            }
        ]""",
    )

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    @staticmethod
    def _default_accepted_quantities(items):
        accepted_items = []
        for entry in items or []:
            item = dict(entry)
            if item.get("quantity_accepted") is None:
                item["quantity_accepted"] = item.get("quantity_suggested")
            accepted_items.append(item)
        return accepted_items

    def on_status_approved(self):
        from client.services.restock_suggestion import (
            create_co_order_from_restock_suggestion,
        )

        update_fields = ["items"]
        self.items = self._default_accepted_quantities(self.items)

        co = create_co_order_from_restock_suggestion(self)
        if co:
            self.customer_order = co
            update_fields.append("customer_order")
        self.save(update_fields=update_fields)

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.items = self._default_accepted_quantities(self.items)
        super().save(*args, **kwargs)
        old_status, self._old_status = self._old_status, self.status
        if old_status != self.status and hasattr(self, f"on_status_{self.status}"):
            getattr(self, f"on_status_{self.status}")()


# @receiver(post_save, sender=Order)
# def add_task_on_order_update(
#     sender: Any,
#     instance: Order,
#     created: bool,
#     *args: Any,
#     **kwargs: Any,
# ):
#     if created:
#         assign_to_user = User.objects.filter(
#             role=UserRoleChoices.PROJECT_MANAGER, is_active=True
#         ).first()
#         description = (
#             (f"New Merchandise Order Received from client: {instance.client.name}")
#             if instance.client
#             else "New Merchandise Order Received"
#         )
#         task = Task.objects.create(
#             project=instance.project,
#             name="New Merchandise Order Received",
#             description=description,
#             status=TaskStatusChoices.PENDING,
#             assignee=assign_to_user,
#         )
#         TaskTaggedObject.objects.create(
#             name=f"Order: {instance.code}",
#             task=task,
#             content_object=instance,
#         )
#
#     else:
#         if instance._old_status != instance.status and hasattr(
#             instance, f"on_set_status_{instance.status}"
#         ):
#             getattr(instance, f"on_set_status_{instance.status}")()


@receiver(post_save, sender=ClientProfile)
def seed_onboarding_checklist(
    sender: Any,
    instance: ClientProfile,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Seed one OnboardingChecklist row when a ClientProfile is first created."""
    if not created:
        return
    try:
        OnboardingChecklist.objects.get_or_create(
            client=instance,
            defaults={
                "steps": default_onboarding_steps(is_one_off=instance.is_one_off)
            },
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error(
            "Failed to seed OnboardingChecklist for client %s: %s", instance.pk, exc
        )


@receiver(post_save, sender=ClientProfile)
def seed_owner_membership(
    sender: Any,
    instance: ClientProfile,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Give the ClientProfile's linked User an Owner ClientMembership.

    Phase 2 tenancy: every CLIENT User needs a membership row. The owner
    user gets Owner role by default. Idempotent so re-saves don't create
    duplicates.
    """
    if not created:
        return
    try:
        ClientMembership.objects.get_or_create(
            client=instance,
            user=instance.user,
            defaults={
                "role": ClientTeamRoleChoices.OWNER,
                "permissions": default_permissions_for(ClientTeamRoleChoices.OWNER),
            },
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error(
            "Failed to seed Owner membership for client %s: %s", instance.pk, exc
        )


@receiver(post_save, sender=Order)
def auto_complete_first_order_step(
    sender: Any,
    instance: Order,
    created: bool,
    *args: Any,
    **kwargs: Any,
):
    """Auto-mark 'first_order' step done when a client's first Order is created."""
    if not created or not instance.client:
        return
    try:
        profile = getattr(instance.client, "client_profile", None)
        if not profile:
            return
        checklist = getattr(profile, "onboarding", None)
        if not checklist or checklist.is_complete:
            return
        if checklist.mark_step_done("first_order"):
            checklist.save(
                update_fields=["steps", "is_complete", "completed_at", "updated_at"]
            )
    except Exception as exc:  # pragma: no cover — defensive
        logger.error("Failed to auto-complete first_order step: %s", exc)
