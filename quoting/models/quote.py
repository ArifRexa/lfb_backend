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
  draft → pending_review → sending → sent → approved → converted (→ Order + PO)
                                → failed (proposal email send failed; retryable)
                                → revision_requested → new draft revision
                                → rejected
                                → expired (auto via celery)
"""

from app.utils import as_money
from decimal import Decimal
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.utils import timezone
from app.utils.mixins.models import ModelMixin
from quoting.constants import (
    CostComponentChoices,
    MarginTypeChoices,
    QuoteStatusChoices,
)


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

    code = models.CharField(max_length=32, unique=True, blank=True, null=True)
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
    failed_at = models.DateTimeField(null=True, blank=True)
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

    def generate_code(self):
        return f"QT-{self.pk:05d}"

    def save(self, *args, **kwargs):
        if not self.expiry_date:
            self.expiry_date = (
                self.quote_date or timezone.now().date()
            ) + timezone.timedelta(days=30)
        if self.pk and self.status != self._old_status:
            ts = f"{self.status}_at"
            if hasattr(self, ts) and not getattr(self, ts):
                setattr(self, ts, timezone.now())
                update_fields = kwargs.get("update_fields")
                if update_fields is not None:
                    kwargs["update_fields"] = list(
                        dict.fromkeys([*update_fields, ts])
                    )
        super().save(*args, **kwargs)
        if self.pk and not self.code:
            self.code = self.generate_code()
            super().save(update_fields=["code"])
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
    custom_design = models.TextField(default="", blank=True)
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

