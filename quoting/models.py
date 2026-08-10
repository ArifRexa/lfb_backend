"""
Quoting models for LFB Scout — Composite Cost Assembly Engine.

ARCHITECTURE:
  PricingRule defines which cost components feed a formula + how margin is applied.
  QuoteLineItem stores component values + calculated price.
  Quote aggregates line items + shipping + tax into a client-facing total.

RULE TYPES:
  fixed_margin   — assembled cost + flat $ per unit (shirts: blank+print+tag+$4)
  percent_margin — assembled cost × (1 + %) (hoodies: (blank+deco) × 1.40)
  fixed_price    — ignore components, price is set (spices: $2.00)
  price_range    — Jana picks from min/max (hats: $11–$14)

QUOTE LIFECYCLE:
  draft → pending_review → sent → approved → converted (→ Order + PO)
                                → revision_requested → new draft revision
                                → rejected
                                → expired (auto via celery)
"""

import secrets
import uuid
from datetime import datetime, time
from app.utils import as_money
from decimal import Decimal
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Sum
from django.utils import timezone
from app.utils.crypto import decrypt_text, encrypt_text
from app.utils.mixins.models import ModelMixin
from project.models.catalog import MerchItem


# ============================================================
# Choices
# ============================================================


class QuoteStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    PENDING_REVIEW = "pending_review", "Pending Review"
    SENT = "sent", "Sent to Client"
    REVISION_REQUESTED = "revision_requested", "Revision Requested"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    EXPIRED = "expired", "Expired"
    CONVERTED = "converted", "Converted to Order"


class MarginTypeChoices(models.TextChoices):
    FIXED_MARGIN = "fixed_margin", "Fixed $ Per Unit"
    PERCENT_MARGIN = "percent_margin", "Percentage Margin"
    FIXED_PRICE = "fixed_price", "Fixed Unit Price"
    PRICE_RANGE = "price_range", "Price Range (Manual)"


class CostComponentChoices(models.TextChoices):
    BLANK_COST = "blank_cost", "Blank / Garment Cost"
    PRINT_COST = "print_cost", "Print / Screen Cost"
    TAGGING_COST = "tagging_cost", "Tagging / Labeling Cost"
    DECORATION_COST = "decoration_cost", "Decoration Cost (Embroidery, DTG)"
    ITEM_COST = "item_cost", "Total Item Cost (Giveaways, Misc)"


class ProposalStatusChoices(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENDING = "sending", "Sending"
    SENT = "sent", "Sent"
    FAILED = "failed", "Send Failed"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    REVISION = "revision", "Revision Requested"
    EXPIRED = "expired", "Expired"
    CONVERTED = "converted", "Converted to Order"


# ============================================================
# PricingRule — Configurable composite pricing formula
# ============================================================


class PricingRule(ModelMixin):
    """
    Composite pricing rule defining how a product category is priced.

    Each rule specifies:
    1. Which cost components feed into the formula (cost_components)
    2. How margin is applied (margin_type + margin_value)
    3. For price_range: min/max bounds for Jana's manual selection
    4. One-time fees (prototype fees, setup fees, etc.)
    5. Vendor-specific setup fees

    Editable via Django admin. Seed data created by migration 0002.
    """

    name = models.CharField(max_length=128)
    category = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Must match Product.category values. e.g. 'shirts', 'hoodies', 'hats'",
    )
    description = models.TextField(default="", blank=True)
    formula_display = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="Human-readable formula for UI, e.g. 'blank + print + tagging + $4.00'",
    )

    # Components that feed into the formula
    cost_components = ArrayField(
        base_field=models.CharField(
            max_length=32, choices=CostComponentChoices.choices
        ),
        default=list,
        blank=True,
        help_text="Which cost fields are used. Empty for fixed_price/price_range.",
    )

    # Margin
    margin_type = models.CharField(max_length=32, choices=MarginTypeChoices.choices)
    margin_value = models.DecimalField(
        max_digits=16,
        decimal_places=4,
        default=Decimal("0.00"),
        help_text="fixed_margin: flat $ (e.g. 4.00). percent_margin: decimal (e.g. 0.40). "
        "fixed_price: the price. price_range: ignored.",
    )

    # Price range bounds (price_range type only)
    price_min = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )
    price_max = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )

    # Cost basis
    use_baseline_cost = models.BooleanField(
        default=True,
        help_text="True = use lowest commercially available price as component source. "
        "False = use actual vendor cost.",
    )

    # One-time fees: [{"name": "Prototype Fee", "default_amount": 75.00}]
    one_time_fees = models.JSONField(default=list, blank=True)
    # Vendor setup fees: [{"vendor_id": 1, "name": "Screen Setup", "amount": 50.00}]
    vendor_setup_fees = models.JSONField(default=list, blank=True)

    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.category})"

    def calculate_unit_price(self, component_costs: dict, range_price=None) -> Decimal:
        if self.margin_type == MarginTypeChoices.FIXED_PRICE:
            return as_money(self.margin_value)

        if self.margin_type == MarginTypeChoices.PRICE_RANGE:
            price = (
                range_price
                if range_price is not None
                else (self.price_min or Decimal("0"))
            )
            clamped = max(
                self.price_min or Decimal("0"),
                min(self.price_max or Decimal("9999"), price),
            )
            return as_money(clamped)

        assembled = sum(
            component_costs.get(c, Decimal("0")) for c in self.cost_components
        )

        if self.margin_type == MarginTypeChoices.FIXED_MARGIN:
            return as_money(assembled + self.margin_value)

        if self.margin_type == MarginTypeChoices.PERCENT_MARGIN:
            return as_money(assembled * (1 + self.margin_value))

        return as_money(assembled)

    def calculate_one_time_fees(self, fee_overrides=None) -> Decimal:
        total = Decimal("0")
        for fee in self.one_time_fees:
            default = Decimal(str(fee.get("default_amount", 0)))
            total += (fee_overrides or {}).get(fee.get("name", ""), default)
        return total


class ShippingMarkupRule(ModelMixin):
    """Shipping: actual_cost × (1 + percentage) + flat_fee. Default: 15% + $2."""

    name = models.CharField(max_length=128, default="Default Shipping Markup")
    percentage_markup = models.DecimalField(
        max_digits=5, decimal_places=4, default=Decimal("0.1500")
    )
    flat_fee = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("2.00")
    )
    is_active = models.BooleanField(default=True)

    def calculate(self, actual_cost: Decimal) -> Decimal:
        return as_money(actual_cost * (1 + self.percentage_markup) + self.flat_fee)

    def __str__(self):
        return f"{self.name}: {self.percentage_markup * 100}% + ${self.flat_fee}"


# ============================================================
# Quote
# ============================================================


class Quote(ModelMixin):
    _old_status = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": "client"},
        related_name="quotes",
    )
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="quotes",
    )
    prepared_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prepared_quotes",
    )

    code = models.CharField(max_length=32, unique=True, blank=True)
    title = models.CharField(max_length=512, default="", blank=True)
    notes = models.TextField(default="", blank=True, help_text="Internal notes")
    client_message = models.TextField(
        default="", blank=True, help_text="Shown to client"
    )

    # Financials
    subtotal = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )
    shipping_estimate = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal("0.00"),
        help_text="Client-facing shipping (with markup)",
    )
    shipping_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal("0.00"),
        help_text="Actual carrier cost",
    )
    tax_rate = models.DecimalField(
        max_digits=5, decimal_places=4, default=Decimal("0.0000")
    )
    tax_amount = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )
    total = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )

    # Status
    status = models.CharField(
        max_length=32,
        choices=QuoteStatusChoices.choices,
        default=QuoteStatusChoices.DRAFT,
    )
    quote_date = models.DateField(default=timezone.now)
    expiry_date = models.DateField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    converted_at = models.DateTimeField(null=True, blank=True)

    # Conversion
    converted_order = models.ForeignKey(
        "client.Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_quote",
    )

    # Versioning
    version = models.PositiveIntegerField(default=1)
    parent_quote = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revisions",
    )

    # Ship-to for shipping estimation
    ship_to_address = models.ForeignKey(
        "user.Address",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} - {self.client.name} - ${self.total}"

    @classmethod
    def generate_code(cls):
        latest = cls.objects.aggregate(max_id=models.Max("id")).get("max_id") or 0
        return f"QT-{latest + 1:05d}"

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = self.generate_code()
        if not self.expiry_date:
            self.expiry_date = (
                self.quote_date or timezone.now().date()
            ) + timezone.timedelta(days=30)
        if self.pk and self.status != self._old_status:
            ts = f"{self.status}_at"
            if hasattr(self, ts) and not getattr(self, ts):
                setattr(self, ts, timezone.now())
        super().save(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    def recalculate_totals(self):
        """Recalculate subtotal, tax, total from line items + service lines."""
        item_total = Decimal("0.00")
        for li in self.line_items.all():
            item_total += li.line_total
        svc_total = Decimal("0.00")
        for sl in self.service_lines.all():
            svc_total += sl.line_total
        self.subtotal = item_total + svc_total
        self.tax_amount = as_money(self.subtotal * self.tax_rate)
        self.total = self.subtotal + self.shipping_estimate + self.tax_amount
        self.save(update_fields=["subtotal", "tax_amount", "total", "updated_at"])


# ============================================================
# QuoteLineItem — stores component costs + calculated price
# ============================================================


class QuoteLineItem(ModelMixin):
    quote = models.ForeignKey(
        Quote, on_delete=models.CASCADE, related_name="line_items"
    )
    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="quote_line_items",
    )
    vendor = models.ForeignKey(
        "purchase_order.Vendor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="quote_line_items",
    )
    pricing_rule = models.ForeignKey(
        PricingRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Rule used at quote time (audit trail)",
    )

    # Description
    description = models.CharField(max_length=512)
    sku = models.CharField(max_length=128, default="", blank=True)
    color = models.CharField(max_length=128, default="", blank=True)
    size = models.CharField(max_length=128, default="", blank=True)
    category = models.CharField(max_length=64, default="shirts", db_index=True)

    # Quantity
    quantity = models.PositiveIntegerField(default=1)

    # Cost components (all nullable — only relevant ones populated per rule)
    blank_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Blank garment cost/unit",
    )
    print_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Print/screen cost/unit",
    )
    tagging_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Tagging cost/unit",
    )
    decoration_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Embroidery/DTG cost/unit",
    )
    item_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Total item cost (giveaways)",
    )

    # Price range selection
    range_price = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Jana's selected price within range",
    )

    # One-time fee overrides: {"Prototype Fee": 100.00}
    fee_overrides = models.JSONField(default=dict, blank=True)

    # Calculated fields
    assembled_cost = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal("0.00"),
        help_text="Sum of components before margin",
    )
    client_unit_price = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal("0.00"),
        help_text="Final per-unit price client sees",
    )
    is_price_override = models.BooleanField(default=False)
    override_price = models.DecimalField(
        max_digits=16, decimal_places=3, null=True, blank=True
    )
    one_time_fee_total = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )
    line_total = models.DecimalField(
        max_digits=16,
        decimal_places=3,
        default=Decimal("0.00"),
        help_text="(unit_price × qty) + one_time_fees",
    )

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.description} x{self.quantity} @ ${self.client_unit_price}"

    def get_component_costs(self) -> dict:
        costs = {}
        for field in [
            "blank_cost",
            "print_cost",
            "tagging_cost",
            "decoration_cost",
            "item_cost",
        ]:
            val = getattr(self, field)
            if val is not None:
                costs[field] = val
        return costs

    def _hydrate_product_markup_base(self):
        """
        When a catalog product is linked and blank/item cost is unset, fill from
        Product.unit_price (standard) or Product.unit_cost (pro bono / barter).
        """
        if not self.product_id:
            return

        from quoting.services.markup_basis import (
            product_cost_component_field,
            resolve_product_markup_base,
        )

        if not self.pricing_rule:
            rule = PricingRule.objects.filter(
                category=self.category, is_active=True
            ).first()
            if rule:
                self.pricing_rule = rule

        quote = getattr(self, "quote", None)
        client = getattr(quote, "client", None) if quote is not None else None
        project = getattr(quote, "project", None) if quote is not None else None
        use_baseline = (
            self.pricing_rule.use_baseline_cost if self.pricing_rule else True
        )

        base = resolve_product_markup_base(
            self.product,
            client=client,
            project=project,
            use_baseline=use_baseline,
        )
        if base is None:
            return

        field = product_cost_component_field(
            self.pricing_rule.cost_components if self.pricing_rule else None
        )
        if getattr(self, field) is None:
            setattr(self, field, base)

    def calculate_price(self):
        self._hydrate_product_markup_base()
        components = self.get_component_costs()

        # Ensure pricing rule is set
        if not self.pricing_rule:
            rule = PricingRule.objects.filter(
                category=self.category, is_active=True
            ).first()
            if rule:
                self.pricing_rule = rule

        # Calculate assembled_cost using only components specified in the pricing rule
        if self.pricing_rule and self.pricing_rule.cost_components:
            self.assembled_cost = sum(
                components.get(c, Decimal("0"))
                for c in self.pricing_rule.cost_components
            )
        else:
            # Fallback: sum all available components (for fixed_price or price_range rules with no components)
            self.assembled_cost = (
                sum(components.values()) if components else Decimal("0.00")
            )

        # Calculate client unit price
        if self.is_price_override and self.override_price is not None:
            self.client_unit_price = self.override_price
        elif self.pricing_rule:
            self.client_unit_price = self.pricing_rule.calculate_unit_price(
                components, self.range_price
            )
        else:
            self.client_unit_price = Decimal("0.00")

        # Calculate one-time fees
        if self.pricing_rule:
            self.one_time_fee_total = self.pricing_rule.calculate_one_time_fees(
                self.fee_overrides or {}
            )
        else:
            self.one_time_fee_total = Decimal("0.00")

        # Calculate line total
        self.line_total = as_money(
            self.client_unit_price * self.quantity + self.one_time_fee_total
        )

    def save(self, *args, **kwargs):
        self.calculate_price()
        super().save(*args, **kwargs)


# ============================================================
# QuoteServiceLine — vendor services (screen printing, etc.)
# ============================================================


class QuoteServiceLine(ModelMixin):
    quote = models.ForeignKey(
        Quote, on_delete=models.CASCADE, related_name="service_lines"
    )
    vendor_service = models.ForeignKey(
        "purchase_order.VendorService", on_delete=models.SET_NULL, null=True, blank=True
    )
    description = models.CharField(max_length=512)
    quantity = models.PositiveIntegerField(default=1)
    vendor_rate = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )
    client_rate = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )
    markup_method = models.CharField(
        max_length=32,
        choices=MarginTypeChoices.choices,
        default=MarginTypeChoices.PERCENT_MARGIN,
    )
    markup_value = models.DecimalField(
        max_digits=16, decimal_places=4, default=Decimal("0.00")
    )
    line_total = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal("0.00")
    )

    def save(self, *args, **kwargs):
        if self.markup_method == MarginTypeChoices.FIXED_MARGIN:
            self.client_rate = self.vendor_rate + self.markup_value
        elif self.markup_method == MarginTypeChoices.PERCENT_MARGIN:
            self.client_rate = self.vendor_rate * (Decimal("1") + self.markup_value)
        elif self.markup_method == MarginTypeChoices.FIXED_PRICE:
            self.client_rate = self.markup_value
        else:
            self.client_rate = self.vendor_rate

        self.client_rate = as_money(Decimal(self.client_rate or Decimal("0.00")))
        self.line_total = as_money(self.client_rate * self.quantity)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ["created_at"]


class ProposalTemplateType(models.TextChoices):
    MERCHANDISE = "merchandise", "Merchandise / Production"
    SERVICE = "service", "Service / Creative"
    MIXED = "mixed", "Mixed (Merchandise + Service)"


class ProposalTemplate(models.Model):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    template_type = models.CharField(
        max_length=20,
        choices=ProposalTemplateType.choices,
        default=ProposalTemplateType.MERCHANDISE,
        help_text=(
            "Determines when this template is auto-selected by Bravo. "
            "Merchandise: quotes with product line items. "
            "Service: design/creative/dev quotes (fee range, no product table). "
            "Mixed: quotes with both products and service hours."
        ),
    )
    merch_items = models.ManyToManyField(
        MerchItem, related_name="proposal_templates", blank=True
    )
    thumbnail = models.ImageField(
        upload_to="quoting/proposal_templates/thumbnails/",
        null=True,
        blank=True,
    )
    html_design = models.TextField(blank=True, default="")
    json_design = models.JSONField(null=True, blank=True)
    created_by = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="proposal_templates",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.template_type})"


class Proposal(ModelMixin):
    _old_status = ""

    PROPOSAL_TO_QUOTE_STATUS = {
        ProposalStatusChoices.DRAFT: QuoteStatusChoices.DRAFT,
        ProposalStatusChoices.SENT: QuoteStatusChoices.SENT,
        ProposalStatusChoices.APPROVED: QuoteStatusChoices.APPROVED,
        ProposalStatusChoices.REJECTED: QuoteStatusChoices.REJECTED,
        ProposalStatusChoices.REVISION: QuoteStatusChoices.REVISION_REQUESTED,
        ProposalStatusChoices.EXPIRED: QuoteStatusChoices.EXPIRED,
        ProposalStatusChoices.CONVERTED: QuoteStatusChoices.CONVERTED,
    }

    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="proposal",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={"role": "client"},
        related_name="quoting_proposals",
    )
    title = models.CharField(max_length=500, blank=True, default="")
    client_email = models.EmailField()
    html_design = models.TextField(blank=True, default="")
    json_design = models.JSONField(null=True, blank=True)
    public_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    status = models.CharField(
        max_length=20,
        choices=ProposalStatusChoices.choices,
        default=ProposalStatusChoices.DRAFT,
    )
    revision_comment = models.TextField(blank=True, null=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True, editable=False)
    revision_at = models.DateTimeField(null=True, blank=True, editable=False)
    expired_at = models.DateTimeField(null=True, blank=True, editable=False)
    converted_at = models.DateTimeField(null=True, blank=True, editable=False)
    send_error = models.TextField(blank=True, default="")
    # Optional partial-approval selections from the public approve action.
    # Null means "full approval" (all quote items/services are approved).
    approved_line_item_ids = models.JSONField(null=True, blank=True, default=None)
    approved_service_line_ids = models.JSONField(null=True, blank=True, default=None)
    expiry_date = models.DateTimeField(
        null=True,
        blank=True,
    )
    is_password_protected = models.BooleanField(default=False)
    password_encrypted = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    # def __init__(self, *args, **kwargs):
    #     super().__init__(*args, **kwargs)
    #     if self.pk:
    #         self._old_status = self.status

    # def clean_status(self, value):
    #     """Stamp the first time the proposal enters each non-draft status."""
    #     if self.status != self._old_status:
    #         timestamp_field = f"{value}_at"
    #         if hasattr(self, timestamp_field) and not getattr(
    #             self, timestamp_field, None
    #         ):
    #             setattr(self, timestamp_field, timezone.now())
    #     return value

    # def save(self, *args, **kwargs):
    #     status_changed = self.status != self._old_status
    #     self.clean_status(self.status)

    #     # ModelMixin.full_clean() stamps the timestamp, but Django only writes
    #     # fields named in update_fields. Include the lifecycle timestamp when
    #     # callers perform a partial status update.
    #     update_fields = kwargs.get("update_fields")
    #     if status_changed and update_fields is not None:
    #         timestamp_field = f"{self.status}_at"
    #         if hasattr(self, timestamp_field):
    #             kwargs["update_fields"] = list(
    #                 dict.fromkeys([*update_fields, timestamp_field])
    #             )

    #     result = super().save(*args, **kwargs)
    #     self._old_status = self.status
    #     return result

    def __str__(self):
        return f"Proposal {self.pk} ({self.status}) — {self.client_email}"

    @property
    def display_title(self) -> str:
        if self.title:
            return self.title
        if self.quote_id and self.quote.title:
            return self.quote.title
        return f"Proposal {self.pk}"

    @staticmethod
    def generate_password() -> str:
        return secrets.token_urlsafe(12)

    def set_proposal_password(self, raw_password: str) -> None:
        self.password_encrypted = encrypt_text(raw_password).decode()

    def check_proposal_password(self, raw_password: str) -> bool:
        if not self.is_password_protected or not self.password_encrypted:
            return False
        try:
            stored = decrypt_text(self.password_encrypted.encode())
        except Exception:
            return False
        return secrets.compare_digest(stored, raw_password)

    def ensure_password(self, raw_password: str | None = None) -> str | None:
        if not self.is_password_protected:
            self.password_encrypted = ""
            return None
        if raw_password:
            self.set_proposal_password(raw_password)
            return None
        if self.password_encrypted:
            return None
        generated = self.generate_password()
        self.set_proposal_password(generated)
        return generated

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            ProposalStatusChoices.APPROVED,
            ProposalStatusChoices.REJECTED,
            ProposalStatusChoices.EXPIRED,
            ProposalStatusChoices.CONVERTED,
        }

    @property
    def is_converted(self) -> bool:
        if self.status == ProposalStatusChoices.CONVERTED:
            return True
        if self.quote_id is None:
            return False
        return self.quote.status == QuoteStatusChoices.CONVERTED

    @property
    def is_expired(self) -> bool:
        if self.status == ProposalStatusChoices.EXPIRED:
            return True
        if self.quote_id is not None:
            quote = self.quote
            if quote.status == QuoteStatusChoices.EXPIRED:
                return True
            if (
                quote.expiry_date
                and quote.expiry_date < timezone.now().date()
                and quote.status
                in (QuoteStatusChoices.SENT, QuoteStatusChoices.REVISION_REQUESTED)
            ):
                return True
        if (
            self.expiry_date
            and self.expiry_date < timezone.now()
            and self.status in (ProposalStatusChoices.SENT, ProposalStatusChoices.REVISION)
        ):
            return True
        return False

    def can_send(self) -> bool:
        return self.status in (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.FAILED,
        ) and not (self.is_expired or self.is_converted)

    def can_approve(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        if self.status == ProposalStatusChoices.APPROVED:
            return False
        if self.status == ProposalStatusChoices.REJECTED:
            return False
        return self.status in {
            ProposalStatusChoices.SENT,
            ProposalStatusChoices.REVISION,
        }

    def can_reject(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        if self.status == ProposalStatusChoices.REJECTED:
            return False
        if self.status == ProposalStatusChoices.APPROVED:
            return False
        return self.status in {
            ProposalStatusChoices.SENT,
            ProposalStatusChoices.REVISION,
        }

    def can_request_revision(self) -> bool:
        if self.is_expired or self.is_converted:
            return False
        return self.status == ProposalStatusChoices.SENT

    def sync_quote_status(self):
        if self.quote_id is None:
            return
        quote_status = self.PROPOSAL_TO_QUOTE_STATUS.get(self.status)
        if quote_status is None:
            return
        quote = self.quote
        if quote.status in (QuoteStatusChoices.CONVERTED, QuoteStatusChoices.EXPIRED):
            return
        if quote.status == quote_status:
            return
        quote.status = quote_status
        quote.save()

    def _ensure_expiry_date(self):
        if self.expiry_date is not None or self.quote_id is None:
            return
        if self.quote.expiry_date:
            default_expiry = datetime.combine(self.quote.expiry_date, time.max)
            self.expiry_date = timezone.make_aware(
                default_expiry, timezone.get_current_timezone()
            )

    def mark_sending(self):
        if not self.can_send():
            raise ValueError(f"Cannot send proposal in '{self.status}' status.")
        self.status = ProposalStatusChoices.SENDING
        self.send_error = ""
        self._ensure_expiry_date()

    def mark_sent(self):
        if self.status != ProposalStatusChoices.SENDING:
            raise ValueError(
                f"Cannot mark proposal as sent from '{self.status}' status."
            )
        self.status = ProposalStatusChoices.SENT
        self.sent_at = timezone.now()
        self.send_error = ""
        self._ensure_expiry_date()
        self.sync_quote_status()

    def mark_failed(self, error_message: str):
        if self.status != ProposalStatusChoices.SENDING:
            return
        self.status = ProposalStatusChoices.FAILED
        self.send_error = (error_message or "Unknown error")[:4000]

    def mark_approved(self):
        if not self.can_approve():
            raise ValueError(self._action_error("approve"))
        self.status = ProposalStatusChoices.APPROVED
        self.approved_at = timezone.now()
        self.sync_quote_status()

    def mark_rejected(self):
        if not self.can_reject():
            raise ValueError(self._action_error("reject"))
        self.status = ProposalStatusChoices.REJECTED
        self.rejected_at = timezone.now()
        self.sync_quote_status()

    def mark_revision_requested(self, comment: str):
        if not self.can_request_revision():
            if self.is_converted:
                raise ValueError("This proposal has been converted to an order.")
            if self.is_expired:
                raise ValueError("This proposal has expired.")
            raise ValueError(
                "Revision can only be requested after the proposal has been sent."
            )
        self.status = ProposalStatusChoices.REVISION
        self.revision_comment = comment
        self.sync_quote_status()

    @classmethod
    def mark_converted_for_quote(cls, quote):
        try:
            proposal = quote.proposal
        except cls.DoesNotExist:
            return None
        if proposal.status == ProposalStatusChoices.CONVERTED:
            return proposal
        proposal.status = ProposalStatusChoices.CONVERTED
        proposal.save(update_fields=["status", "updated_at"])
        return proposal

    def _action_error(self, action: str) -> str:
        if self.is_converted:
            return "This proposal has been converted to an order."
        if self.is_expired:
            return "This proposal has expired."
        if self.status == ProposalStatusChoices.APPROVED:
            return "Proposal is already approved."
        if self.status == ProposalStatusChoices.REJECTED:
            return "Proposal is already rejected."
        if self.status in (
            ProposalStatusChoices.DRAFT,
            ProposalStatusChoices.SENDING,
            ProposalStatusChoices.FAILED,
        ):
            return f"Cannot {action} a proposal that has not been sent."
        return f"Cannot {action} proposal in '{self.status}' status."

    def clean_status(self, value):
        """Stamp the first time the proposal enters each non-draft status."""
        if self.status != self._old_status:
            timestamp_field = f"{value}_at"
            if hasattr(self, timestamp_field) and not getattr(
                self, timestamp_field, None
            ):
                setattr(self, timestamp_field, timezone.now())
        return value

# ============================================================
# Proposal Interview — Q&A intake for proposal generation
# ============================================================


class ProposalInterview(ModelMixin):
    """
    Stores answers from the 15-question proposal interview.
    Created in one shot via submit — no draft/layer state.
    """

    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="proposal_interview",
        null=True,
        blank=True,
    )
    proposal = models.OneToOneField(
        Proposal,
        on_delete=models.SET_NULL,
        related_name="proposal_interview",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        related_name="proposal_interviews",
        limit_choices_to={"role": "client"},
    )
    title = models.CharField(max_length=500, blank=True, default="")
    answers = models.JSONField(default=dict, blank=True)
    primary_type = models.CharField(max_length=50, blank=True, default="")
    generated_sections = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ProposalInterview {self.pk} ({self.primary_type or 'unknown'})"

    @property
    def source(self) -> str:
        return "quote" if self.quote_id else "standalone"

    @property
    def client_email(self) -> str:
        return self.client.email if self.client else ""


# ============================================================
# Conversion Interview — Q&A gate before convert_to_order
# ============================================================


class ConversionInterviewStatusChoices(models.TextChoices):
    PENDING = "pending", "Pending"
    COMPLETED = "completed", "Completed"


class ConversionInterview(ModelMixin):
    """
    Jana answers conversion questions after client approval, before CO/PO creation.
    """

    proposal = models.OneToOneField(
        Proposal,
        on_delete=models.CASCADE,
        related_name="conversion_interview",
    )
    quote = models.OneToOneField(
        Quote,
        on_delete=models.CASCADE,
        related_name="conversion_interview",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=20,
        choices=ConversionInterviewStatusChoices.choices,
        default=ConversionInterviewStatusChoices.PENDING,
    )
    questions_snapshot = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions shown when the interview was created",
    )
    answers = models.JSONField(default=dict, blank=True)
    completed_by = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ConversionInterview {self.pk} ({self.status}) proposal={self.proposal_id}"

    @property
    def is_pending(self) -> bool:
        return self.status == ConversionInterviewStatusChoices.PENDING

    @property
    def is_completed(self) -> bool:
        return self.status == ConversionInterviewStatusChoices.COMPLETED
