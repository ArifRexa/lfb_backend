from decimal import Decimal
from django.db.models import F, UniqueConstraint
from django.utils import timezone
from inventory.constants import MovementTypeChoices
from typing import Any
from inventory.models import Product
from purchase_order.constants import OrderStatusChoices
from purchase_order.models.vendor import VendorService
from django.db import models
from django.contrib.contenttypes.fields import GenericRelation

from app.utils.mixins.models import ModelMixin
from user.constants import UserRoleChoices


class Order(ModelMixin):
    _old_status = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_status = self.status

    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        related_name="purchase_orders",
        null=True,
        blank=True,
    )
    vendor = models.ForeignKey(
        "Vendor",
        on_delete=models.CASCADE,
        related_name="purchase_orders",
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
        null=True,
        blank=True,
    )
    sale_order = models.ForeignKey(
        "client.order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_orders",
    )
    order_date = models.DateField()
    due_date = models.DateField(
        null=True,
        blank=True,
    )
    mailing_address = models.TextField(default="", blank=True)
    shipping_address = models.TextField(default="", blank=True)
    ship_via = models.CharField(max_length=255, blank=True, default="")
    vendor_account_number = models.CharField(max_length=255, blank=True, default="")
    code = models.BigIntegerField(
        unique=True, editable=True, null=True, blank=True, help_text="PO ID"
    )
    message_to_vendor = models.TextField(blank=True, default="")
    is_blind_shipping = models.BooleanField(default=False)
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

    assets = GenericRelation("library.Asset", related_query_name="purchase_order")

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

    def clean_status(self, value):
        if self.status != self._old_status and not getattr(self, f"{value}_at", None):
            setattr(self, f"{value}_at", timezone.now())
        return value

    def on_status_placed(self):
        pass


class OrderVendorService(ModelMixin):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="vendor_services",
    )
    vendor_service = models.ForeignKey(
        VendorService,
        on_delete=models.PROTECT,
        related_name="vendor_services",
        null=True,
        help_text="vendor service or product",
    )
    description = models.TextField(default="", blank=True)
    rate = models.DecimalField(max_digits=20, decimal_places=2)
    quantity = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=20, decimal_places=2)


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
        max_digits=20, decimal_places=2, null=True, blank=True
    )
    amount = models.GeneratedField(
        expression=F("unit_cost") * F("quantity"),
        output_field=models.DecimalField(max_digits=10, decimal_places=2),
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
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        help_text="Client order item for which the product is procured.",
    )

    color = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=["client", "product", "order", "color"],
                name="unique_color_variant_for_client",
            )
        ]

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
        if not value and self.order and self.order.client:
            return self.order.client
        return value
