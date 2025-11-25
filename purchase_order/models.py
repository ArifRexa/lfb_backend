from django.db import models

from app.utils.mixins.models import ModelMixin, NameModelMixin
from user.constants import UserRoleChoices


class Vendor(NameModelMixin):
    email = models.EmailField(null=True, blank=True)


class PurchaseOrder(ModelMixin):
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
    mailing_address = models.TextField()
