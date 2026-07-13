from django.contrib.postgres.fields import ArrayField
from django.db import models

from app.schemas import PackageSchema
from app.utils.fields import SchemaField
from app.utils.mixins.models import ModelMixin
from client.models import OrderItem
from inventory.models import InventoryLocation, Product
from purchase_order.models.order import Order


class ReceiveShipment(ModelMixin):
    purchase_order = models.ForeignKey(
        Order,
        on_delete=models.PROTECT,
        related_name="receive_shipments",
        help_text="The PO this shipment is for",
    )
    staff = models.ForeignKey(
        "user.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="receive_shipments",
        help_text="The staff who received the shipment",
    )
    tracking_number = models.CharField(
        max_length=255,
        help_text="The tracking number of the shipment",
        blank=True,
        default="",
    )
    carrier = models.CharField(
        max_length=255,
        help_text="The carrier of the shipment",
        blank=True,
        default="",
    )
    total_weight = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="The total weight of the shipment in pounds (lbs)",
        blank=True,
        null=True,
    )


class ReceiveShipmentItem(ModelMixin):
    shipment = models.ForeignKey(
        ReceiveShipment,
        on_delete=models.CASCADE,
        related_name="items",
        help_text="The shipment this item is for",
    )
    purchase_order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.CASCADE,
        related_name="receive_shipment_items",
        help_text="The purchase order item this item is for",
        null=True,
        blank=True,
    )
    inventory_location = models.ForeignKey(
        InventoryLocation,
        on_delete=models.CASCADE,
        related_name="receive_shipment_items",
        help_text="The inventory location this item is for",
        null=True,
        blank=True,
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="receive_shipment_items",
        null=True,
        blank=True,
    )
    quantity = models.IntegerField(
        help_text="The quantity of the product received",
    )

    packages = ArrayField(
        default=list,
        blank=True,
        help_text="The packages in the shipment",
        base_field=SchemaField(schema=PackageSchema),
    )

    def clean_product(self, value: Product):
        if value is None and self.purchase_order_item:
            self.product = self.purchase_order_item.product
