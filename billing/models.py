from django.db.models.functions import Cast, Coalesce
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any
from django import dispatch
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.db.models import F, DecimalField, signals, Case, When, Value
from django.utils import timezone
import re

from app.utils.mixins.models import ModelMixin, NameModelMixin
from app.utils.fields import MoneyField
from billing.constants import (
    BillStatusChoices,
    PayableBillStatusChoices,
    TaxTypeChoices,
    DiscountTypeChoices,
    BillSourceChoices,
)
from client.constants import ClientBillingTypeChoices
from project.constants import ProjectStatusChoices
from user.constants import UserRoleChoices
from django.db.models.signals import post_save
from django.dispatch import receiver


_expr_invoice_tax_total = Case(
    When(
        tax_type=TaxTypeChoices.PERCENTAGE,
        then=F("taxable_amount") * F("tax_value") / Value(100),
    ),
    When(
        tax_type=TaxTypeChoices.AMOUNT,
        then=F("tax_value"),
    ),
    default=Value(Decimal("0.00")),
    output_field=MoneyField(),
)  # expression for Invoice.tax_amount GeneratedField, defined here to reduce redundancy.  Default is 0.00 instead of null to simplify calculations

_expr_invoice_discount_total = Case(
    When(
        discount_type=DiscountTypeChoices.PERCENTAGE,
        then=F("subtotal") * F("discount_value") / Value(100),
    ),
    When(discount_type=DiscountTypeChoices.AMOUNT, then=F("discount_value")),
    default=Value(Decimal("0.00")),
    output_field=MoneyField(),
)  # expression for Invoice.discount_amount GeneratedField, defined here to reduce redundancy. Default is 0.00 instead of null to simplify calculations


class Bill(ModelMixin):
    """
    Bill/Invoice model for client billing..
    """

    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    # Reference fields
    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        related_name="bills",
        help_text="Client this bill is for",
    )

    order = models.ForeignKey(
        "client.Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bills",
        help_text="Optional: Sales order this bill is for",
    )

    # purchase_orders = models.ManyToManyField(
    #     "purchase_order.Order",
    #     blank=True,
    #     related_name="bills",
    #     help_text="Optional: Purchase orders this bill is for (can be multiple)",
    # )

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
        help_text="Optional: Project this bill is for",
    )

    # Address fields
    ship_to_address = models.ForeignKey(
        "user.Address",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Shipping address for this bill",
    )
    billing_address = models.ForeignKey(
        "user.Address",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Billing address for this bill",
    )

    # Bill identification
    # code = models.CharField(
    #     max_length=24,
    #     unique=True,
    #     null=True,
    #     blank=True,
    #     help_text="Unique bill number (e.g., INV-001)",
    # )

    # Financial calculations
    subtotal = MoneyField(
        default=Decimal("0.00"),
        help_text="Subtotal before tax and discount (calculated on frontend and stored here for reference)",
    )

    # Tax details
    tax_type = models.CharField(
        max_length=16,
        choices=TaxTypeChoices.choices,
        default=TaxTypeChoices.PERCENTAGE,
        help_text="Type of tax calculation (percentage or fixed amount)",
    )

    tax_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Tax value (percentage if tax_type is percentage, fixed amount if tax_type is amount)",
    )

    taxable_amount = MoneyField(
        default=Decimal("0.00"),
        help_text="Total amount of taxable items (used for tax calculation)",
    )

    tax_total = models.GeneratedField(
        expression=_expr_invoice_tax_total,
        db_persist=True,
        output_field=MoneyField(),
        help_text="Total tax amount",
    )

    # Discount details
    discount_type = models.CharField(
        max_length=16,
        choices=DiscountTypeChoices.choices,
        default=DiscountTypeChoices.PERCENTAGE,
        help_text="Type of discount calculation (percentage or fixed amount)",
    )

    discount_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Discount value (percentage if discount_type is percentage, fixed amount if discount_type is amount)",
    )

    discount_total = models.GeneratedField(
        expression=_expr_invoice_discount_total,
        db_persist=True,
        output_field=MoneyField(),
    )

    # Total amount
    total_amount = models.GeneratedField(
        expression=F("subtotal")
        + _expr_invoice_tax_total
        - _expr_invoice_discount_total,
        db_persist=True,
        output_field=MoneyField(),
        help_text="Total amount after tax and discount",
    )

    # Bill dates
    bill_date = models.DateField(
        auto_now_add=True, help_text="Date when bill was created"
    )
    due_date = models.DateField(null=True, blank=True, help_text="Payment due date")

    # Additional information
    notes = models.TextField(
        blank=True,
        default="",
        help_text="Additional notes or instructions for the client",
    )

    # Status tracking
    status = models.CharField(
        max_length=32,
        choices=BillStatusChoices.choices,
        default=BillStatusChoices.DRAFT,
        help_text="Current status of the bill",
    )

    # Email tracking
    is_mailed = models.BooleanField(
        default=False, help_text="Whether bill has been emailed to client"
    )
    mailed_at = models.DateTimeField(
        null=True, blank=True, help_text="When the bill was emailed to client"
    )

    # Status timestamps
    draft_at = models.DateTimeField(
        auto_now_add=True, help_text="When bill was created as draft"
    )
    approved_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was approved"
    )
    sent_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was sent to client"
    )
    paid_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was marked as paid"
    )
    deposited_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was marked as paid"
    )
    cancelled_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was cancelled"
    )

    # Source tracking (for auto-generated bills from email)
    source = models.CharField(
        max_length=20,
        choices=BillSourceChoices.choices,
        default=BillSourceChoices.MANUAL,
        help_text="How this bill was created (manual or auto-generated from email)",
    )
    billing_email = models.ForeignKey(
        "integration.BillingEmail",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_bills",
        help_text="Billing email that generated this bill (if source=email)",
    )

    # PDF storage via GenericRelation to Asset model
    assets = GenericRelation(
        "library.Asset",
        related_query_name="bills",
        help_text="Generated PDF bills and related documents",
    )

    qbo_id = models.CharField(
        default="", blank=True, help_text="QBO invoice id", max_length=255
    )

    @property
    def code(self):
        return f"INV-{self.pk:05d}"

    def clean_status(self, value):
        """Set timestamp when status changes."""
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    def attach_pdf(self, pdf_file, details="Generated bill PDF"):
        """
        Attach a PDF file to this bill as an Asset.

        Args:
            pdf_file: File object or path to PDF
            details: Description of the asset

        Returns:
            Asset: Created asset instance
        """
        from library.models import Asset
        from library.constants import AssetTypeChoices, FileTypeChoices
        from django.contrib.contenttypes.models import ContentType

        bill_content_type = ContentType.objects.get_for_model(self)

        asset = Asset.objects.create(
            file=pdf_file,
            content_type=bill_content_type,
            object_id=self.id,
            asset_type=AssetTypeChoices.BILL_INVOICE,
            file_type=FileTypeChoices.DOCUMENT,
            details=details,
            tags=["invoice", "bill", self.code],
        )

        return asset

    def save(self, *args, **kwargs):
        """Save the bill instance."""
        super().save(*args, **kwargs)

        if self.status in [BillStatusChoices.DRAFT]:
            self.project.status = ProjectStatusChoices.BILLABLE
        elif self.status in [BillStatusChoices.APPROVED, BillStatusChoices.SENT]:
            self.project.status = ProjectStatusChoices.BILLED
        elif self.status in [
            BillStatusChoices.PAID,
            BillStatusChoices.DEPOSITED,
        ] and self.project.billing_type not in [ClientBillingTypeChoices.RETAINER]:
            self.project.status = ProjectStatusChoices.PAID
        self.project.save()

    def __str__(self):
        return f"{self.code} - {self.client.name} - {self.total_amount}"

    def get_vendor_invoices(self):
        """
        Get all vendor invoice assets linked to this bill.

        Returns:
            QuerySet of Asset instances
        """
        from library.models import Asset

        return Asset.objects.filter(billvendorinvoice__bill=self).distinct()

    def get_bill_pdfs(self):
        """
        Get only the final bill PDF assets (not vendor invoices).

        Returns:
            QuerySet of Asset instances
        """
        from library.models import Asset

        return self.assets.exclude(
            id__in=self.get_vendor_invoices().values_list("id", flat=True)
        )

    class Meta:
        ordering = ["-bill_date", "-created_at"]
        indexes = [
            models.Index(fields=["client", "status"]),
            models.Index(fields=["bill_date"]),
            models.Index(fields=["due_date"]),
        ]


class PayableBill(NameModelMixin):
    """Model for bills that can be paid to vendors/other parties."""

    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    code = models.CharField(max_length=255, default="", blank=True)

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        limit_choices_to={
            "app_label__in": ["user", "purchase_order"],
            "model__in": ["user", "vendor"],
        },
    )
    object_id = models.PositiveIntegerField()

    payee = GenericForeignKey(
        ct_field="content_type",
        fk_field="object_id",
    )
    line_items = models.JSONField(default=dict, blank=True)
    subtotal = MoneyField(
        default=Decimal(0),
        help_text="Subtotal before tax and markup",
    )
    tax_type = models.CharField(
        max_length=16,
        choices=TaxTypeChoices.choices,
        default=TaxTypeChoices.PERCENTAGE,
        help_text="Type of tax calculation (percentage or fixed amount)",
    )
    tax_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal(0),
        help_text="Tax value (percentage if tax_type is percentage, fixed amount if tax_type is amount)",
    )
    tax_total = MoneyField(
        default=Decimal(0),
        help_text="Calculated tax amount",
    )
    discount_type = models.CharField(
        max_length=16,
        choices=DiscountTypeChoices.choices,
        default=DiscountTypeChoices.PERCENTAGE,
        help_text="Type of discount calculation (percentage or fixed amount)",
    )
    discount_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal(0),
        help_text="Discount value (percentage if discount_type is percentage, fixed amount if discount_type is amount)",
    )
    discount_total = MoneyField(
        default=Decimal(0),
        help_text="Calculated discount amount",
    )
    total_amount = models.GeneratedField(
        expression=F("subtotal") + F("tax_total") - F("discount_total"),
        output_field=MoneyField(),
        db_persist=True,
    )

    bill_date = models.DateField(
        auto_now_add=True, help_text="Date when bill was created", db_index=True
    )
    due_date = models.DateField(null=True, blank=True, help_text="Payment due date")

    status = models.CharField(
        max_length=32,
        choices=PayableBillStatusChoices.choices,
        default=PayableBillStatusChoices.PENDING,
        help_text="Current status of the bill",
        db_index=True,
    )
    pending_at = models.DateTimeField(
        auto_now_add=True, help_text="When bill was created as pending"
    )
    paid_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was marked as paid"
    )
    qbo_id = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text="QuickBooks ID for this payable bill",
    )
    approved_at = models.DateTimeField(
        null=True, blank=True, help_text="When bill was approved"
    )
    is_recurring = models.BooleanField(default=False, help_text="is_recurring")
    next_recurring_date = models.DateField(
        null=True, blank=True, help_text="next_recurring_date"
    )
    end_date = models.DateField(
        null=True, blank=True, help_text="end_date for recurring bill"
    )
    run_day = models.PositiveBigIntegerField(
        null=True, blank=True, help_text="Day of month to run recurring bill (1-28)"
    )
    parent = models.ForeignKey(
        "self",
        related_name="recurring_bills",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    start_date = models.DateField(
        null=True, blank=True, help_text="start_date for recurring bill"
    )

    def clean_status(self, value):
        """Set timestamp when status changes."""
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    class Meta:
        ordering = ["-bill_date", "-created_at"]
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
        ]


class Invoice(Bill):
    class Meta:
        proxy = True


class InvoiceProductLineItem(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, related_name="product_lines", on_delete=models.CASCADE
    )
    product = models.ForeignKey(
        "inventory.Product",
        related_name="+",
        on_delete=models.CASCADE,
    )

    description = models.TextField(default="", blank=True)
    parent = models.ForeignKey(
        "self",
        related_name="sub_lines",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )

    is_taxable = models.BooleanField(default=False)

    quantity = models.PositiveIntegerField(default=1)
    unit_price = MoneyField(default=Decimal(0))
    unit_cost = MoneyField(default=Decimal(0))

    markup_type = models.CharField(
        max_length=16, choices=DiscountTypeChoices.choices, blank=True, default=""
    )
    markup = models.FloatField(null=True, blank=True)

    amount = models.GeneratedField(
        expression=models.ExpressionWrapper(
            F("unit_price") * F("quantity"),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )

    ref_co_item = models.ForeignKey(
        "client.OrderItem", on_delete=models.SET_NULL, null=True, blank=True
    )

    unit_cost_breakdown = models.JSONField(
        default=dict,
        null=True,
        blank=True,
        help_text="For auditing- how the unit cost was built for this item",
    )  # saving billing.views.InvoiceViewSet.get_project_co_items:unit_cost_breakdown for reference as it contributed to calculate the unit_cost


class InvoiceVendorServiceLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="vendor_service_lines"
    )
    vendor_service = models.ForeignKey(
        "purchase_order.VendorService", on_delete=models.DO_NOTHING
    )
    description = models.TextField(default="", blank=True)
    rate = MoneyField()
    quantity = models.IntegerField(default=1)
    amount = MoneyField(default=Decimal(0))

    is_taxable = models.BooleanField(default=False)

    ref_po_vendor_service = models.ForeignKey(
        "purchase_order.OrderVendorService",
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
    )


class InvoiceAdditionalFeeLine(NameModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="additional_fee_lines"
    )
    description = models.TextField(default="", blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = MoneyField()
    amount = models.GeneratedField(
        expression=models.ExpressionWrapper(
            F("unit_price") * F("quantity"),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    is_taxable = models.BooleanField(default=False)

    ref_project_additional_service = models.ForeignKey(
        "project.ProjectAdditionalFee",
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
    )


class InvoiceTaskLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, related_name="task_lines", on_delete=models.CASCADE
    )
    task = models.OneToOneField(
        "project.Task",
        related_name="invoice_task_line",
        on_delete=models.SET_NULL,
        null=True,
    )
    description = models.TextField(default="", blank=True)
    elapsed_hour = models.FloatField(default=0)
    hourly_rate = MoneyField(default=Decimal(0))
    amount = models.GeneratedField(
        expression=models.ExpressionWrapper(
            F("elapsed_hour") * F("hourly_rate"),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    is_taxable = models.BooleanField(default=False)


class ProjectTimeTrackerLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="project_tracker_lines"
    )
    project = models.ForeignKey("project.Project", on_delete=models.DO_NOTHING)
    elapsed_hour = models.FloatField(default=0)
    hourly_rate = MoneyField(default=Decimal(0))

    amount = models.GeneratedField(
        expression=models.ExpressionWrapper(
            F("elapsed_hour") * F("hourly_rate"),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    is_taxable = models.BooleanField(default=False)


class InvoicePOLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="purchase_order_lines"
    )
    purchase_order = models.ForeignKey(
        "purchase_order.Order", on_delete=models.DO_NOTHING
    )
    items = models.ManyToManyField(
        "purchase_order.OrderItem",
        through="InvoicePOLineItem",
        blank=True,
        related_name="invoice_po_lines",
        help_text="Purchase order items included in this invoice PO group line",
    )
    services = models.ManyToManyField(
        "purchase_order.OrderVendorService",
        blank=True,
        through="InvoiceVendorServiceLineItem",
        related_name="invoice_po_lines",
        help_text="Purchase order vendor services included in this invoice PO group line",
    )
    name = models.CharField(default="", blank=True, max_length=255)
    description = models.TextField(default="", blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_cost = MoneyField(default=Decimal(0))
    unit_price = MoneyField(default=Decimal(0))
    cost_tax = MoneyField(default=Decimal(0))
    markup = models.FloatField(null=True, blank=True)
    markup_type = models.CharField(
        max_length=16, choices=DiscountTypeChoices.choices, blank=True, default=""
    )
    markup_amount = models.GeneratedField(
        expression=Case(
            When(
                markup_type=DiscountTypeChoices.PERCENTAGE,
                then=(
                    F("unit_cost")
                    * Cast(F("quantity"), DecimalField(max_digits=16, decimal_places=2))
                    * F("markup")
                    / Value(100)
                ),
            ),
            When(
                markup_type=DiscountTypeChoices.AMOUNT,
                then=F("markup")
                * Cast(F("quantity"), DecimalField(max_digits=16, decimal_places=2)),
            ),
            default=Value(Decimal("0.00")),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    amount = models.GeneratedField(
        expression=(
            F("unit_price") * F("quantity")
            + Coalesce(F("cost_tax"), Value(0))
            + Case(
                When(
                    markup_type=DiscountTypeChoices.PERCENTAGE,
                    then=(
                        F("unit_cost")
                        * F("quantity")
                        * Coalesce(F("markup"), Value(0))
                        / Value(100)
                    ),
                ),
                When(
                    markup_type=DiscountTypeChoices.AMOUNT,
                    then=Coalesce(F("markup"), Value(0)) * F("quantity"),
                ),
                default=Value(Decimal("0.00")),
                output_field=MoneyField(),
            )
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    is_taxable = models.BooleanField(default=False)


class InvoicePOLineItem(ModelMixin):
    """
    Junction model linking grouped invoice PO lines to source PO items.
    A single invoice PO line can contain multiple PO items with the same description.
    """

    invoice_po_line = models.ForeignKey(
        "InvoicePOLine",
        on_delete=models.CASCADE,
        related_name="po_item_links",
    )
    po_item = models.ForeignKey(
        "purchase_order.OrderItem",
        on_delete=models.DO_NOTHING,
        related_name="invoice_po_item_links",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["invoice_po_line", "po_item"],
                name="uniq_invoice_po_line_po_item",
            )
        ]


class InvoiceVendorServiceLineItem(ModelMixin):
    invoice_po_line = models.ForeignKey(
        "InvoicePOLine",
        on_delete=models.CASCADE,
        related_name="po_service_links",
    )
    po_vendor_service = models.ForeignKey(
        "purchase_order.OrderVendorService",
        on_delete=models.DO_NOTHING,
        related_name="invoice_po_service_links",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["invoice_po_line", "po_vendor_service"],
                name="uniq_invoice_po_line_po_vendor_service",
            )
        ]


class InvoiceShipmentLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="shipment_lines"
    )
    shipment = models.ForeignKey("client.Shipment", on_delete=models.PROTECT)
    description = models.TextField(default="", blank=True)
    amount = MoneyField(default=Decimal(0))
    is_taxable = models.BooleanField(default=False)


class InvoiceCOLine(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="customer_order_lines"
    )
    customer_order = models.ForeignKey("client.Order", on_delete=models.DO_NOTHING)
    items = models.ManyToManyField(
        "client.OrderItem",
        through="InvoiceCOLineItem",
        blank=True,
        related_name="invoice_co_lines",
        help_text="CO items included in this invoice CO group line",
    )
    services = models.ManyToManyField(
        "purchase_order.OrderVendorService",
        blank=True,
        through="InvoiceCOVendorServiceLineItem",
        related_name="invoice_co_lines",
        help_text="CO vendor services included in this invoice CO group line",
    )
    name = models.CharField(default="", blank=True, max_length=255)
    description = models.TextField(default="", blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_cost = MoneyField(default=Decimal(0))
    unit_price = MoneyField(default=Decimal(0))
    cost_tax = MoneyField(default=Decimal(0))
    markup = models.FloatField(null=True, blank=True)
    markup_type = models.CharField(
        max_length=16, choices=DiscountTypeChoices.choices, blank=True, default=""
    )
    markup_amount = models.GeneratedField(
        expression=Case(
            When(
                markup_type=DiscountTypeChoices.PERCENTAGE,
                then=(
                    F("unit_cost")
                    * Cast(F("quantity"), DecimalField(max_digits=16, decimal_places=2))
                    * F("markup")
                    / Value(100)
                ),
            ),
            When(
                markup_type=DiscountTypeChoices.AMOUNT,
                then=F("markup")
                * Cast(F("quantity"), DecimalField(max_digits=16, decimal_places=2)),
            ),
            default=Value(Decimal("0.00")),
            output_field=MoneyField(),
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    amount = models.GeneratedField(
        expression=(
            F("unit_price") * F("quantity")
            + Coalesce(F("cost_tax"), Value(0))
            + Case(
                When(
                    markup_type=DiscountTypeChoices.PERCENTAGE,
                    then=(
                        F("unit_cost")
                        * F("quantity")
                        * Coalesce(F("markup"), Value(0))
                        / Value(100)
                    ),
                ),
                When(
                    markup_type=DiscountTypeChoices.AMOUNT,
                    then=Coalesce(F("markup"), Value(0)) * F("quantity"),
                ),
                default=Value(Decimal("0.00")),
                output_field=MoneyField(),
            )
        ),
        output_field=MoneyField(),
        db_persist=True,
    )
    is_taxable = models.BooleanField(default=False)


class InvoiceCOLineItem(ModelMixin):
    """
    Junction model linking grouped invoice PO lines to source PO items.
    A single invoice PO line can contain multiple PO items with the same description.
    """

    invoice_co_line = models.ForeignKey(
        "InvoiceCOLine",
        on_delete=models.CASCADE,
        related_name="co_item_links",
    )
    co_item = models.ForeignKey(
        "client.OrderItem",
        on_delete=models.DO_NOTHING,
        related_name="invoice_co_item_links",
    )


class InvoiceCOVendorServiceLineItem(ModelMixin):
    invoice_co_line = models.ForeignKey(
        "InvoiceCOLine",
        on_delete=models.CASCADE,
        related_name="co_service_links",
    )
    vendor_service = models.ForeignKey(
        "purchase_order.OrderVendorService",
        on_delete=models.DO_NOTHING,
        related_name="invoice_co_service_links",
    )


class InvoicePayment(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="payments"
    )
    amount = MoneyField(help_text="Amount of the payment")
    qbo_id = models.CharField(
        max_length=512, default="", blank=True, help_text="QuickBooks ID"
    )


class InvoiceAsset(ModelMixin):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="invoice_assets"
    )
    asset = models.ForeignKey(
        "library.Asset",
        on_delete=models.DO_NOTHING,
        related_name="+",
        help_text="Vendor invoice asset",
    )
    is_email_attachment = models.BooleanField(
        default=False,
        help_text="whether to send this as an email attachment with the bill",
    )


class QBOWebhookLog(ModelMixin):
    data = models.JSONField(blank=True, null=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    passed_at = models.DateTimeField(null=True, blank=True)
    error_msg = models.TextField(blank=True, default="")


@dispatch.receiver(signal=signals.post_save, sender=Invoice)
def post_save_invoice(sender, instance: Invoice, created=False, **kwargs):
    # if bill is linked to a project with adhoc or proposal billing, update project status
    if instance.project:
        if instance.project.billing_type in [
            ClientBillingTypeChoices.ADHOC,
            ClientBillingTypeChoices.PROPOSAL,
        ]:
            if created:
                instance.project.status = ProjectStatusChoices.BILLED
            else:
                if instance.status == BillStatusChoices.PAID:
                    instance.project.status = ProjectStatusChoices.PAID
        instance.project.latest_invoice = instance
        instance.project.save()
    if instance.status == BillStatusChoices.PAID:
        from purchase_order.models import OrderItem, OrderVendorService

        po_item_ids = set(
            [
                pid
                for item in instance.line_items.get("products", [])
                for pid in item.get("po_item_ids", [])
            ]
        )
        vendor_service_ids = set(
            [
                item.get("order_service_id")
                for item in instance.line_items.get("vendor_services", [])
                if item.get("order_service_id") is not None
            ]
        )
        vendors = {}
        for i in OrderItem.objects.select_related(
            "order", "order__vendor", "product", "product__parent"
        ).filter(id__in=po_item_ids):
            order = i.order
            if order.vendor not in vendors:
                vendors[order.vendor] = {
                    "products": [],
                    "services": [],
                    "subtotal": Decimal(0),
                    "tax_orders": set(),
                    "shipping_orders": set(),
                }
            vendors[order.vendor]["products"].append(
                {
                    "product_id": i.product.parent_id,
                    "product_name": i.product.parent.name,
                    "variant_id": i.product_id,
                    "variant_name": i.product.name,
                    "color": i.color,
                    "unit_cost": i.unit_cost,
                    "quantity": i.quantity,
                    "received_quantity": i.received_quantity,
                    "total_cost": i.unit_cost * i.received_quantity,
                }
            )
            if i.order not in vendors[order.vendor]["tax_orders"]:
                vendors[order.vendor]["tax_orders"].add(i.order)
            if i.order not in vendors[order.vendor]["shipping_orders"]:
                vendors[order.vendor]["shipping_orders"].add(i.order)
            vendors[order.vendor]["subtotal"] += i.unit_cost * i.received_quantity
        for i in OrderVendorService.objects.select_related(
            "order", "order__vendor"
        ).filter(id__in=vendor_service_ids):
            order = i.order
            if order.vendor not in vendors:
                vendors[order.vendor] = {
                    "products": [],
                    "services": [],
                    "subtotal": Decimal(0),
                    "tax_orders": set(),
                    "shipping_orders": set(),
                }
            vendors[order.vendor]["services"].append(
                {
                    "name": i.vendor_service.name,
                    "description": i.description,
                    "amount": i.amount,
                }
            )
            if i.order not in vendors[order.vendor]["tax_orders"]:
                vendors[order.vendor]["tax_orders"].add(i.order)
            if i.order not in vendors[order.vendor]["shipping_orders"]:
                vendors[order.vendor]["shipping_orders"].add(i.order)
            vendors[order.vendor]["subtotal"] += i.amount

        from billing.constants import TaxTypeChoices
        from billing.models import PayableBill

        for i, j in vendors.items():
            subtotal = j["subtotal"] + sum(
                [i.shipping_cost or 0 for i in j["shipping_orders"]]
            )
            tax_value = sum([i.tax_amount or 0 for i in j["tax_orders"]])
            total = subtotal + tax_value
            payable = PayableBill(
                name=f"Bill for {i.name}",
                payee=i,
                subtotal=j["subtotal"],
                tax_type=TaxTypeChoices.AMOUNT,
                tax_value=tax_value,
                line_items=json.loads(
                    json.dumps(
                        {
                            "products": j.get("products", []),
                            "services": j.get("services", []),
                        },
                        default=str,
                    )
                ),
            )

            payable.save()
