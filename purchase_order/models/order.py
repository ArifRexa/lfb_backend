from django.db.models import UniqueConstraint
from inventory.constants import MovementTypeChoices
from typing import Any
from inventory.models import Product
from purchase_order.models.vendor import VendorService
from django.db import models

from app.utils.mixins.models import ModelMixin
from user.constants import UserRoleChoices


class Order(ModelMixin):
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

    message_to_vendor = models.TextField(blank=True, default="")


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
    quantity = models.PositiveIntegerField()
    rate = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    received_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            UniqueConstraint(fields=["product", "order"], name="unique_po_product")
        ]

    def build_stock_movement_for_item_shipment(self, staff=None, note=""):
        quantity_delta = self.received_quantity - self._old_received_quantity
        product: Product = self.product
        return product.build_stock_movement(
            movement_type=MovementTypeChoices.SHIPMENT,
            quantity_delta=quantity_delta,
            staff=staff,
            note=note,
        )

    def receive_item_shipment(self, staff=None, note=""):
        if stock_movement := self.build_stock_movement_for_item_shipment(
            staff=staff, note=note
        ):
            stock_movement.save()
