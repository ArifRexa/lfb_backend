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


class OrderItem(ModelMixin):
    purchase_order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
    )
    vendor_service = models.ForeignKey(
        VendorService,
        on_delete=models.PROTECT,
        related_name="order_items",
        null=True,
        help_text="vendor service or product",
    )
    description = models.TextField(default="", blank=True)
    rate = models.DecimalField(max_digits=20, decimal_places=2)
    quantity = models.PositiveIntegerField(default=0)
    amount = models.GeneratedField(
        expression=models.F("rate") * models.F("quantity"),
        output_field=models.DecimalField(max_digits=20, decimal_places=2),
        db_persist=True,
    )
