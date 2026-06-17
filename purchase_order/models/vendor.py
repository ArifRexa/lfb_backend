from django.db import models
from django.db.models import F
from app.utils.mixins.models import NameModelMixin
from django.db.models.functions import Cast, Concat
from purchase_order.constants import VendorTypeChoices


class PricingGroup(NameModelMixin):
    description = models.TextField(default="", blank=True)


class Vendor(NameModelMixin):
    email = models.EmailField(null=True, blank=True)
    website = models.URLField(null=True, blank=True)
    phone_number = models.CharField(max_length=20, default="", blank=True)
    address = models.TextField(null=True, blank=True)
    tax_id = models.CharField(max_length=100, default="", blank=True)
    notes = models.TextField(null=True, blank=True)
    mailing_address = models.TextField(default="", blank=True)
    account_number = models.CharField(max_length=255, default="", blank=True)
    vendor_type = models.CharField(
        default=VendorTypeChoices.OTHER,
        choices=VendorTypeChoices.choices,
    )
    code = models.GeneratedField(
        expression=Concat(
            models.Value("VN-"),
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
    lead_time_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Number of days it typically takes for this vendor to fulfill an order.",
    )
    charges_shipping = models.BooleanField(
        default=False,
        help_text=(
            "True if this vendor typically charges a shipping fee on POs. "
            "Used by the badge engine (rule po_no_shipping_cost) to suppress "
            "false positives on vendors where free/included shipping is the norm."
        ),
    )

    path_place_order = models.CharField(
        max_length=512,
        default="",
        blank=True,
        help_text="integration `place order` function path. i.e. for s&s: 'purchase_order.integrations.ssactivewear:place_order'",
    )
    path_cancel_order = models.CharField(
        max_length=512,
        default="",
        blank=True,
        help_text="integration `cancel order` function path. i.e. for s&s: 'purchase_order.integrations.ssactivewear:cancel_order'",
    )

    followup_threshold_days = models.PositiveIntegerField(
        default=2,
        help_text="Days post-PO send to wait before follow-up",
    )
    followup_channel_preference = models.CharField(
        max_length=10,
        choices=[
            ("email", "Email reply-thread"),
            ("phone", "Phone call (Slack ping)"),
            ("portal", "Vendor portal"),
        ],
        default="email",
    )
    primary_contact_name = models.CharField(
        max_length=255,
        default="",
        blank=True,
    )
    primary_contact_email = models.EmailField(
        null=True,
        blank=True,
    )
    integration_code = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="integration code. i.e. for s&s: 'ssactivewear'. To dynamically use the integration services.",
    )


class VendorService(NameModelMixin):
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.CASCADE,
        related_name="services",
    )
    description = models.TextField(default="", blank=True)


class VendorServicePricing(NameModelMixin):
    PRICE_TYPE_CHOICES = [
        ("per_unit", "Per Unit"),
        ("flat", "Flat Fee"),
        ("percent", "Percentage"),
    ]

    service = models.ForeignKey(
        VendorService,
        on_delete=models.CASCADE,
        related_name="pricing",
    )
    min_qty = models.PositiveIntegerField(null=True, blank=True)
    max_qty = models.PositiveIntegerField(
        null=True,
        blank=True,
    )
    price = models.DecimalField(max_digits=20, decimal_places=2)
    price_type = models.CharField(
        max_length=20,
        choices=PRICE_TYPE_CHOICES,
        default="per_unit",
        blank=True,
        null=True,
    )
    group = models.ForeignKey(
        PricingGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_pricing",
    )
