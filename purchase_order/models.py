from curses import qiflush
from django.conf.locale import de
from django.db import models

from app.utils.mixins.models import ModelMixin, NameModelMixin
from user.constants import UserRoleChoices


class Vendor(NameModelMixin):
    email = models.EmailField(null=True, blank=True)


class PurchaseOrder(ModelMixin):
    project = models.ForeignKey(
        "project.Project",
        on_delete=models.CASCADE,
        related_name="purchase_orders",
        null=True,
        blank=True,
    )
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.CASCADE,
        related_name="purchase_orders",
    )
    client = models.ForeignKey(
        "user.User",
        on_delete=models.CASCADE,
        limit_choices_to={"role": UserRoleChoices.CLIENT},
    )
    order_date = models.DateField()
    due_date = models.DateField(
        null=True,
        blank=True,
    )
    mailing_address = models.TextField(default="", blank=True)
    shipping_address = models.TextField(default="", blank=True)
    ship_via = models.CharField(max_length=255, blank=True, default="")
    permit_no = models.CharField(max_length=255, blank=True, default="")

    message_to_vendor = models.TextField(blank=True, default="")


class OrderItem(ModelMixin):
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.CASCADE,
        related_name="items",
    )
    description = models.TextField()
    rate = models.DecimalField(max_digits=20, decimal_places=2)
    quantity = models.PositiveIntegerField(default=0)
    amount = models.GeneratedField(
        expression=models.F("rate") * models.F("quantity"),
        output_field=models.DecimalField(max_digits=20, decimal_places=2),
        db_persist=True,
    )
