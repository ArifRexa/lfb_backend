from decimal import Decimal
from pkgutil import resolve_name
from typing import Any

from django.contrib.contenttypes.fields import GenericRelation
from django.db import models
from django.db.models import F, Prefetch, UniqueConstraint, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from app.utils.mixins.models import ModelManager, ModelMixin, ModelQuerySet
from inventory.constants import MovementTypeChoices, shirt_size_order_case
from inventory.models import Product
from project.models import Project
from purchase_order.constants import OrderStatusChoices, VendorOverrideReasonChoices
from purchase_order.models.vendor import Vendor, VendorService
from user.constants import UserRoleChoices


class OrderQuerySet(ModelQuerySet):
    def with_items(self):
        return self.prefetch_related(
            Prefetch(
                "items",
                queryset=OrderItem.objects.select_related("product")
                .alias(
                    product_category=Coalesce(
                        NullIf("product__category", Value("")),
                        NullIf("product__parent__category", Value("")),
                        NullIf("product__parent__parent__category", Value("")),
                        Value(""),
                    ),
                    size_rank=shirt_size_order_case("product__parent__name"),
                )
                .order_by("product_category", "size_rank"),
            ),
        )


class OrderManager(ModelManager):
    def get_queryset(self):
        return OrderQuerySet(self.model)

    def with_items(self):
        return self.get_queryset().with_items()


class Order(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    name = models.CharField(max_length=255, blank=True, default="")

    task = models.ForeignKey(
        "project.Task",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_orders",
        help_text="Task to control the PO. i.e. update the status of the PO, create tasks for the PO, etc.",
    )

    vendor = models.ForeignKey(
        "Vendor",
        on_delete=models.CASCADE,
        related_name="purchase_orders",
    )
    vendor_override_reason = models.CharField(
        max_length=32,
        choices=VendorOverrideReasonChoices.choices,
        blank=True,
        default="",
        help_text="Reason for overriding the vendor",
    )
    vendor_override_notes = models.TextField(
        blank=True,
        default="",
        help_text="Notes about the vendor override",
    )
    sale_order = models.ForeignKey(
        "client.order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_orders",
    )  # DEPRECATED: use sale_order instead
    order_date = models.DateField()
    due_date = models.DateField(
        null=True,
        blank=True,
        help_text="Desired delivery date",
    )
    code = models.BigIntegerField(
        unique=True, editable=True, null=True, blank=True, help_text="PO ID"
    )
    message_to_vendor = models.TextField(blank=True, default="")

    status = models.CharField(
        max_length=32,
        choices=OrderStatusChoices.choices,
        default=OrderStatusChoices.PENDING,
    )
    status_description = models.TextField(
        blank=True,
        default="",
        help_text="Additional details about the current status of the shipment",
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
    processed_at = models.DateTimeField(null=True, blank=True, editable=False)
    canceled_at = models.DateTimeField(null=True, blank=True, editable=False)

    original_send_message_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Gmail message ID of the original PO send email for threading",
    )
    followup_attempts = models.PositiveIntegerField(
        default=0,
        help_text="Number of follow-up attempts made to vendor",
    )

    ship_via = models.CharField(max_length=255, blank=True, default="")
    tracking_number = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Shipping tracking number. i.e. UPS/Fedex tracking number",
    )
    is_blind_shipping = models.BooleanField(default=False)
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

    integration_order_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="Order ID from Vendors Portal",
    )

    shipping_cost = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal(0)
    )
    tax_amount = models.DecimalField(
        max_digits=16, decimal_places=3, default=Decimal(0)
    )

    attn_to = models.CharField(max_length=255, blank=True, default="")

    assets = GenericRelation("library.Asset", related_query_name="purchase_order")

    integration_data = models.JSONField(
        default=dict,
        blank=True,
        null=True,
        help_text="Data from the integration (think Thread, Sanmar, etc.)",
    )

    objects = OrderManager()

    @classmethod
    def generate_code(cls) -> int:
        latest_code = (
            Order.objects.aggregate(max_code=models.Max("code")).get("max_code") or 0
        )
        return latest_code + 1

    def clean_code(self, value):
        if not value:
            return self.generate_code()
        return value

    @property
    def is_order_items_fully_received(self) -> bool:
        for item in self.items.all():
            if item.received_quantity < item.quantity:
                return False
        return True

    @property
    def po_number(self) -> str:
        return f"PO-{self.code}"

    def line_summary(self) -> str:
        items = self.items.all()
        if not items:
            return "No items"
        summary_parts = []
        for item in items[:3]:
            product_name = item.product.name[:20] if item.product else "Unknown"
            summary_parts.append(f"{item.quantity}x {product_name}")
        if len(items) > 3:
            summary_parts.append(f"+{len(items) - 3} more")
        return ", ".join(summary_parts)

    @property
    def days_since_placed(self) -> int:
        if not self.placed_at:
            return 0
        return (timezone.now() - self.placed_at).days

    @property
    def total(self) -> Decimal:
        annotated_total = getattr(self, "_annotated_total", None)
        if annotated_total is not None:
            return annotated_total
        total = Decimal("0")
        for item in self.items.all():
            if item.amount:
                total += item.amount
        return total

    @total.setter
    def total(self, value: Decimal) -> None:
        self._annotated_total = value

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    def save(self, *args, **kwargs) -> None:
        status_at_was_set = (
            self.status and getattr(self, f"{self.status}_at") is not None
        )
        super().save(*args, **kwargs)
        if (
            self.status != self._old_status
            and not status_at_was_set
            and hasattr(self, f"on_status_{self.status}")
        ):
            getattr(self, f"on_status_{self.status}")()


class OrderVendorService(ModelMixin):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="vendor_services",
    )
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="vendor_service_items"
    )
    vendor_service = models.ForeignKey(
        VendorService,
        on_delete=models.PROTECT,
        related_name="vendor_services",
        null=True,
        help_text="vendor service or product",
    )
    client_order_item = models.ForeignKey(
        to="client.OrderItem",
        null=True,
        blank=True,
        related_name="linked_services",
        on_delete=models.CASCADE,
        help_text="if this is a service for an order item",
    )
    customer_order = models.ForeignKey(
        to="client.Order",
        blank=True,
        null=True,
        related_name="po_service_items",
        help_text="if this is a service for a customer order",
        on_delete=models.DO_NOTHING,
    )
    description = models.TextField(default="", blank=True)
    rate = models.DecimalField(max_digits=20, decimal_places=3)
    quantity = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=20, decimal_places=3)
    ordering = models.PositiveSmallIntegerField(
        default=0
    )  # for manual ordering of services within an order


class OrderItem(ModelMixin):
    _old_received_quantity = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_received_quantity = self.received_quantity

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="purchase_orders"
    )

    unit_cost = models.DecimalField(
        max_digits=20, decimal_places=3, null=True, blank=True
    )
    amount = models.GeneratedField(
        expression=F("unit_cost") * F("quantity"),
        output_field=models.DecimalField(max_digits=10, decimal_places=3),
        db_persist=True,
    )
    quantity = models.PositiveIntegerField(help_text="Ordered quantity")
    received_quantity = models.PositiveIntegerField(default=0)

    client = models.ForeignKey(
        "user.ClientUser",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        help_text="Client for whom the product is procured. If not set, defaults to the order's client (if any).",
    )

    client_order_item = models.ForeignKey(
        "client.OrderItem",
        on_delete=models.CASCADE,
        # null=True,
        # blank=True,
        help_text="Client order item for which the product is procured.",
        related_name="purchase_order_items",
    )

    color = models.CharField(max_length=255, blank=True, default="")

    # class Meta:
    #     constraints = [
    #         UniqueConstraint(
    #             fields=["client", "product", "order", "color"],
    #             name="unique_color_variant_for_client",
    #         )
    #     ]

    def build_stock_movement_for_item_shipment(self, staff=None, note=""):
        quantity_delta = self.received_quantity - self._old_received_quantity
        product: Product = self.product
        return product.build_stock_movement(
            movement_type=MovementTypeChoices.SHIPMENT_OUT,
            quantity_delta=quantity_delta,
            staff=staff,
            note=note,
        )

    def receive_item_shipment(self, staff=None, note=""):
        if stock_movement := self.build_stock_movement_for_item_shipment(
            staff=staff, note=note
        ):
            stock_movement.save()

    def clean_client(self, value):
        if not value and self.order:
            try:
                # purchase_order.Order has no direct client field — fall back through sale_order
                client = getattr(self.order, "client", None)
                if client:
                    return client
                if self.order.sale_order_id and self.order.sale_order:
                    return self.order.sale_order.client
            except Exception:
                pass
        return value
