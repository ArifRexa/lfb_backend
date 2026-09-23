import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.db.models import (
    Case,
    F,
    IntegerField,
    OuterRef,
    Prefetch,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Concat, NullIf
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from simple_history.models import HistoricalRecords

from app.utils.fields import SchemaField
from app.utils.mixins.models import ModelManager, ModelMixin, ModelQuerySet
from client.constants import (
    RESTOCK_LINK_MAX_AGE_SECONDS,
    OrderStatusChoices,
    RestockRejectReasonChoices,
    RestockSuggestionStatusChoices,
    ShipmentStatusChoices,
)
from client.schemas import (
    COAdditionalInfoSchema,
    CustomItemListSchema,
    EndCustomerAddressSchema,
)
from inventory.constants import (
    ReservationKindChoices,
    ReservationStatusChoices,
    shirt_size_order_case,
    shirt_size_order_whens,
    shirt_size_stripped_name,
)
from inventory.models import InventoryReservation, Product
from learning.models import NameModelMixin
from project.constants import TaskStatusChoices
from user.models import Address, User, UserRoleChoices

CLIENT_USER_MODEL = "user.ClientUser"
USER_MODEL = "user.User"

logger = logging.getLogger(__name__)


class OrderQuerySet(ModelQuerySet):
    def with_items(self):
        return self.prefetch_related(
            Prefetch(
                "items",
                queryset=OrderItem.objects.select_related("product")
                .alias(
                    _name=Case(
                        When(
                            product__display_name=Value(""),
                            then=F("product__name"),
                        ),
                        default=F("product__display_name"),
                    ),
                )
                .alias(
                    _sort_name=shirt_size_stripped_name("_name"),
                    size_rank=Case(
                        *shirt_size_order_whens("_name", match_suffix=True),
                        *shirt_size_order_whens("product__parent__name"),
                        default=Value(100),
                        output_field=IntegerField(),
                    ),
                )
                .order_by("_sort_name", "size_rank"),
            )
        )


class ShipmentQuerySet(ModelQuerySet):
    def with_items(self):
        return self.prefetch_related(
            Prefetch(
                "items",
                queryset=ShipmentItem.objects.select_related("product")
                .alias(
                    _name=Case(
                        When(
                            product__display_name=Value(""),
                            then=F("product__name"),
                        ),
                        default=F("product__display_name"),
                    ),
                )
                .alias(
                    _sort_name=shirt_size_stripped_name("_name"),
                    size_rank=Case(
                        *shirt_size_order_whens("_name", match_suffix=True),
                        *shirt_size_order_whens("product__parent__name"),
                        default=Value(100),
                        output_field=IntegerField(),
                    ),
                )
                .order_by("_sort_name", "size_rank"),
            )
        )


class RestockSuggestionQuerySet(ModelQuerySet):
    def with_items(self):
        """Prefetch ordered items with product and derived quantity_reserved."""
        return self.prefetch_related(
            Prefetch(
                "items",
                queryset=RestockSuggestionItem.objects.with_quantity_reserved()
                .select_related("product")
                .alias(
                    _name=Case(
                        When(
                            product__display_name=Value(""),
                            then=F("product__name"),
                        ),
                        default=F("product__display_name"),
                    ),
                )
                .alias(
                    _sort_name=shirt_size_stripped_name("_name"),
                    size_rank=Case(
                        *shirt_size_order_whens("_name", match_suffix=True),
                        *shirt_size_order_whens("product__parent__name"),
                        default=Value(100),
                        output_field=IntegerField(),
                    ),
                )
                .order_by("_sort_name", "size_rank"),
            )
        )


class RestockSuggestionManager(ModelManager):
    queryset_class = RestockSuggestionQuerySet

    def with_items(self):
        return self.get_queryset().with_items()


class ShipmentManager(ModelManager):
    def get_queryset(self):
        return ShipmentQuerySet(self.model)

    def with_items(self):
        return self.get_queryset().with_items()


class OrderManager(ModelManager):
    def get_queryset(self):
        return OrderQuerySet(self.model)

    def with_items(self):
        return self.get_queryset().with_items()


class Company(NameModelMixin):
    logo = models.ImageField(upload_to="company/logos/", blank=True, null=True)
    phones = ArrayField(models.CharField(max_length=15), blank=True, null=True)
    address = models.TextField(blank=True, default="")
    website = models.URLField(blank=True, null=True)
    email = models.EmailField(unique=True, blank=True, null=True)
    shipstation_store_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="ShipStation store ID. Without 'se-' prefix.",
    )
    shopify_store_code = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Shopify store code. Example: 'lfb-scout', for lfb-scout.myshopify.com",
    )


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
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_profiles",
    )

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


class clientShopRole(ModelMixin):
    """An additional role that can be assigned to client users."""

    role = models.CharField(max_length=32, help_text="Additional role name")
    permission = models.JSONField(default=dict, blank=True)


class AdditionalStoreInfo(ModelMixin):
    # DEPRECATED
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
    order_date = models.DateField(null=True, blank=True, default=timezone.localdate)
    end_customer_address = SchemaField(
        schema=EndCustomerAddressSchema,
        blank=True,
        null=True,
        help_text=(
            "Destination of the client's end customer (e.g. Shopify buyer). "
            "Stored as JSON so we do not create an Address record. "
            "Use ship_to_address for the client's own saved addresses."
        ),
    )

    shopify_order_id = models.CharField(max_length=255, blank=True, default="")
    custom_items = SchemaField(
        schema=CustomItemListSchema,
        default=list,
        blank=True,
        help_text="Custom items added to the order (i.e. items not in the product catalog)",
    )
    is_restock_order = models.BooleanField(
        default=False, help_text="Whether this order is a restock suggestion order"
    )
    additional_info = SchemaField(
        schema=COAdditionalInfoSchema,
        blank=True,
        null=True,
        help_text="Additional information about the order",
    )

    objects = OrderManager()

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

    @property
    def subtotal(self) -> Decimal:
        catalog_total = sum(
            (item.amount or Decimal("0") for item in self.items.all()),
            start=Decimal("0"),
        )
        custom_total = sum(
            (
                Decimal(str(item["unit_price"])) * (item.get("quantity") or 0)
                for item in (self.custom_items or [])
                if item.get("unit_price") is not None
            ),
            start=Decimal("0"),
        )
        return catalog_total + custom_total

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
        decimal_places=3,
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
        decimal_places=3,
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

    amount = models.GeneratedField(
        expression=F("unit_price") * F("quantity"),
        output_field=models.DecimalField(max_digits=16, decimal_places=3),
        db_persist=True,
        help_text="Amount of the order item sales",
    )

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
    objects = ShipmentManager()
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        related_name="shipments",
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
    order_date = models.DateField(null=True, blank=True, default=timezone.localdate)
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
    # recipient = models.CharField(
    #     max_length=255,
    #     blank=True,
    #     default="",
    #     help_text="Recipient name imported from ShipStation CSV",
    # )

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
    canceled_at = models.DateTimeField(null=True, blank=True, editable=False)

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
        decimal_places=3,
        default=Decimal(0),
        help_text="Subtotal of the shipment products",
        db_comment="Subtotal of the shipment products",
    )
    tax_amount = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal(0),
        null=True,
        blank=True,
        help_text="Tax amount of the shipment",
        db_comment="Tax amount of the shipment",
    )
    shipping_amount = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        default=Decimal(0),
        help_text="Shipping amount of the shipment from Integration (ShipStation, etc.)",
        db_comment="Shipping amount of the shipment from Integration. Might not be the actual shipping amount.",
    )
    shipping_amount_override = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Actual Shipping amount of the shipment",
        db_comment="Actual Shipping amount of the shipment",
    )

    amount = models.GeneratedField(
        expression=(
            F("subtotal")
            + Coalesce(F("tax_amount"), Value(Decimal("0")))
            + Coalesce(
                F("shipping_amount_override"),
                F("shipping_amount"),
                Value(Decimal("0")),
            )
        ),
        output_field=models.DecimalField(max_digits=16, decimal_places=3),
        db_persist=True,
    )

    amount_paid = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal(0),
        help_text="Amount paid for the shipment",
        db_comment="Amount paid for the shipment",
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
    tracking_url = models.URLField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    estimated_delivery_date = models.DateField(null=True, blank=True)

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
            "(length, width, height)."
        ),
    )
    total_weight = models.FloatField(
        null=True, blank=True, help_text="Total weight of the shipment in ounces"
    )

    end_customer_address = SchemaField(
        schema=EndCustomerAddressSchema,
        default=dict,
        blank=True,
        null=True,
        help_text="End customer address for the shipment. Precedence over ship_to_address.",
    )
    custom_items = SchemaField(
        schema=CustomItemListSchema,
        default=list,
        blank=True,
        help_text="Custom items added to the shipment",
    )

    def clean_client(self, value):
        if self.order:
            return self.order.client
        return value

    def calculate_subtotal(self) -> Decimal:
        items_total = (
            sum(
                (item.amount or Decimal("0") for item in self.items.all()),
                start=Decimal("0"),
            )
            if self.pk
            else Decimal("0")
        )
        custom_total = sum(
            (
                Decimal(str(item["unit_price"])) * (item.get("quantity") or 0)
                for item in (self.custom_items or [])
                if item.get("unit_price") is not None
            ),
            start=Decimal("0"),
        )
        return items_total + custom_total

    def save(self, *args, **kwargs):
        self.subtotal = self.calculate_subtotal()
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
        max_digits=20, decimal_places=3, null=True, blank=True
    )
    amount = models.GeneratedField(
        expression=F("unit_price") * F("quantity"),
        output_field=models.DecimalField(max_digits=10, decimal_places=3),
        db_persist=True,
    )


class RestockSuggestion(ModelMixin):
    _old_status = ""
    objects = RestockSuggestionManager()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    client = models.ForeignKey(
        "user.User", on_delete=models.CASCADE, related_name="restock_suggestions"
    )
    # public_token = models.UUIDField(
    #     default=uuid.uuid4,
    #     unique=False,
    #     editable=True,
    # )
    status = models.CharField(
        max_length=32,
        choices=RestockSuggestionStatusChoices.choices,
        default=RestockSuggestionStatusChoices.PENDING,
    )

    date = models.DateField(
        null=True,
        blank=True,
        help_text="Pulling date of the restock suggestion. i.e. the CSV date of the toast sales report",
        default=timezone.now,
    )

    pending_at = models.DateTimeField(auto_now_add=True)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    client_approved_at = models.DateTimeField(null=True, blank=True)
    # approved_with_edits_at = models.DateTimeField(null=True, blank=True)

    customer_order = models.ForeignKey(
        "client.Order",
        on_delete=models.CASCADE,
        related_name="+",
        null=True,
        blank=True,
        help_text="Customer order created from this restock suggestion",
    )
    history = HistoricalRecords()

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    @property
    def is_expired(self) -> bool:
        if self.status in {
            RestockSuggestionStatusChoices.APPROVED,
            RestockSuggestionStatusChoices.REJECTED,
        }:
            return False
        anchor = self.email_sent_at or self.pending_at
        return timezone.now() > anchor + timedelta(seconds=RESTOCK_LINK_MAX_AGE_SECONDS)

    def on_status_approved(self):
        from client.services.restock_suggestion import (
            create_co_order_from_restock_suggestion,
        )
        from inventory.services.reservation import (
            release_for_restock_suggestion,
            transfer_restock_to_co,
        )

        co = create_co_order_from_restock_suggestion(self)
        if co is not None:
            # Move the location-level holds from this suggestion's items onto
            # the CO items so stock stays reserved until the order is delivered.
            transfer_restock_to_co(self, list(co.items.select_related("order")))
        else:
            release_for_restock_suggestion(self, note="Approved without an order")
        self.customer_order = co
        super().save(update_fields=["customer_order"])

    def on_status_rejected(self):
        from inventory.services.reservation import release_for_restock_suggestion

        release_for_restock_suggestion(self, note="Restock suggestion rejected")

    @transaction.atomic
    def delete(self, *args, **kwargs):
        from inventory.services.reservation import release_for_restock_suggestion

        release_for_restock_suggestion(self, note="Restock suggestion deleted")
        return super().delete(*args, **kwargs)

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.status != self._old_status:
            if hasattr(self, f"on_status_{self.status}"):
                getattr(self, f"on_status_{self.status}")()
            # Persist the status timestamp set by clean_status when callers pass
            # a narrow update_fields list (e.g. auto-reject with ["status"]).
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                ts_field = f"{self.status}_at"
                if hasattr(self, ts_field):
                    kwargs["update_fields"] = {*update_fields, ts_field}
        super().save(*args, **kwargs)


class RestockSuggestionItemQuerySet(ModelQuerySet):
    def with_quantity_reserved(self):
        """Annotate ``_quantity_reserved`` = active location-level holds."""
        held = (
            InventoryReservation.objects.filter(
                restock_suggestion_item_id=OuterRef("pk"),
                kind=ReservationKindChoices.RESERVED,
                status=ReservationStatusChoices.ACTIVE,
            )
            .values("restock_suggestion_item_id")
            .annotate(total=Sum("quantity"))
            .values("total")[:1]
        )
        return self.annotate(
            _quantity_reserved=Coalesce(
                Subquery(held, output_field=IntegerField()), Value(0)
            )
        )


class RestockSuggestionItemManager(ModelManager):
    queryset_class = RestockSuggestionItemQuerySet

    def with_quantity_reserved(self):
        return self.get_queryset().with_quantity_reserved()


class RestockSuggestionItem(ModelMixin):
    """One suggested restock line for a client's weekly restock suggestion.

    ``is_active`` (from ModelMixin) is the soft-delete flag: inactive lines are
    shown with ``reject_reason`` but never reserve stock or reach the CO.
    ``quantity_reserved`` is derived from ``InventoryReservation`` rows that
    point at this line.
    """

    restock_suggestion = models.ForeignKey(
        "client.RestockSuggestion",
        on_delete=models.CASCADE,
        related_name="items",
    )
    ordering = models.PositiveIntegerField(
        default=0, help_text="Display order within the suggestion"
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="restock_suggestion_items",
    )
    toast_product_identifier = models.CharField(max_length=255, blank=True, default="")
    product_name = models.CharField(max_length=255, blank=True, default="")
    image = models.CharField(
        max_length=1024,
        null=True,
        blank=True,
        help_text="Snapshot of the product image URL at suggestion time",
    )
    quantity_sold = models.PositiveIntegerField(default=0)
    quantity_suggested = models.PositiveIntegerField(default=0)
    quantity_accepted = models.PositiveIntegerField(default=0)
    minimum_order_quantity = models.PositiveIntegerField(default=0)
    gross_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0"),
        help_text="Gross sales amount for the product in the report period",
    )
    reject_reason = models.CharField(
        max_length=32,
        choices=RestockRejectReasonChoices.choices,
        blank=True,
        default="",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)

    history = HistoricalRecords()
    objects = RestockSuggestionItemManager()

    class Meta:
        ordering = ["ordering", "id"]
        indexes = [
            models.Index(
                fields=["restock_suggestion", "ordering"],
                name="rsitem_suggestion_ordering_idx",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.product_name or self.toast_product_identifier} "
            f"x{self.quantity_accepted} (suggestion #{self.restock_suggestion_id})"
        )

    def clean_rejected_at(self, value):
        if self.reject_reason and not value:
            return timezone.now()
        return value

    @property
    def quantity_reserved(self) -> int:
        annotated = getattr(self, "_quantity_reserved", None)
        if annotated is not None:
            return int(annotated)
        if not self.pk:
            return 0
        total = InventoryReservation.objects.filter(
            restock_suggestion_item_id=self.pk,
            kind=ReservationKindChoices.RESERVED,
            status=ReservationStatusChoices.ACTIVE,
        ).aggregate(total=Sum("quantity"))["total"]
        return int(total or 0)

    @property
    def desired_reserved_quantity(self) -> int:
        """Units this line should hold: ``quantity_accepted`` while active.

        ``quantity_accepted`` always mirrors ``quantity_suggested`` until the
        client edits it (see ``client.services.hattie_b._new_item`` and the
        serializer).
        """
        if not self.is_active:
            return 0
        return int(self.quantity_accepted or 0)


class ProductSubstitute(ModelMixin):
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="substitutes"
    )
    substitute = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="substitute_for"
    )
    ordering = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("product", "substitute")
        ordering = ["ordering", "id"]
