import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.dateparse import parse_datetime

from app.utils.mixins.models import ModelManager, ModelMixin, ModelQuerySet
from notification.constants import NotificationTypeChoices
from notification.models import Notification
from project.models import Task
from user.constants import UserRoleChoices
from user.models import ClientUser, User

logger = logging.getLogger(__name__)

SHOPIFY_INTEGRATION_SCHEMA = {
    "type": "object",
    "patternProperties": {
        ".+": {
            "type": "object",
            "required": ["id", "last_sync_at"],
            "properties": {
                "id": {"type": ["string", "integer"]},
                "last_sync_at": {"type": "string", "format": "date-time"},
            },
            "additionalProperties": False,
        }
    },
    "additionalProperties": False,
}


class ProductModelQuerySet(ModelQuerySet):
    def with_mismatch_annotations(self):
        """
        - Annotate each product with `location_qty_mismatch`, the difference between
          `quantity` and summed `inventory_locations` quantities (positive means
          missing units, negative means overcount).
        """

        return self.annotate(
            location_qty_mismatch=models.F("quantity")
            - models.Sum("inventory_locations__quantity"),
        )


class ProductModelManager(ModelManager):
    def get_queryset(self):
        return ProductModelQuerySet(self.model).with_mismatch_annotations()


class Product(ModelMixin):
    _old_quantity = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.pk:
            self._old_quantity = self.quantity

    client = models.ForeignKey(
        ClientUser, on_delete=models.CASCADE, related_name="products"
    )
    name = models.CharField(
        max_length=512,
    )
    parent = models.ForeignKey(
        "self", blank=True, null=True, on_delete=models.CASCADE, related_name="variants"
    )
    image = models.ImageField(upload_to="inventory/products", null=True, blank=True)
    sku = models.CharField(max_length=512, default="", blank=True)
    quantity = models.PositiveIntegerField(default=0)
    alert_on_quantity = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="if the quantity reaches this value, generate notification and task",
    )
    unit_price = models.DecimalField(
        blank=True, null=True, decimal_places=2, max_digits=16
    )
    order = models.PositiveSmallIntegerField(default=0)
    category = models.CharField(max_length=512, default="", blank=True)
    shopify_integration = models.JSONField(
        blank=True,
        null=True,
        help_text="Schema: {<store_name>: {id, last_sync_at}}",
    )

    objects = ProductModelManager()

    def save(self, *args, **kwargs):
        instance = super().save(*args, **kwargs)
        # fire low stock alerts only when the quantity actually dropped and is now at/below the alert threshold
        if (
            self._old_quantity is not None
            and self.alert_on_quantity is not None
            and self.quantity < self._old_quantity
            and self.quantity <= self.alert_on_quantity
        ):
            self._handle_low_stock_alert()
        return instance

    def _handle_low_stock_alert(self):
        # if stock is lower than or equal to the `alert_on_quantity`, add task and notification for the `PRODUCTION_LEAD`s and add task
        managers = User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD,
            is_active=True,
        ).order_by("id")

        if not managers:
            self.logger.info(
                "Low stock alert skipped for product %s (%s): no active product manager found",
                self.pk,
                self.name,
            )
            return

        self._create_low_stock_task_and_notification(managers)

    def _create_low_stock_task_and_notification(self, managers):
        description = (
            f"Inventory for {self.name} dropped below the alert threshold "
            f"({self.quantity}/{self.alert_on_quantity}). Please investigate and restock."
        )

        with transaction.atomic():
            Task.objects.create(
                name=f"Restock {self.parent.name + ': ' + self.name if self.parent else self.name}",
                description=description,
                assignee=managers.first() if managers else None,
            )
            Notification.add_notification(
                title=f"Low stock alert: {self.name}",
                message=description,
                notification_type=NotificationTypeChoices.LOW_STOCK_ALERT,
                content_object=self,
                recipients=managers,
            )


class InventoryLocation(ModelMixin):
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="inventory_locations"
    )
    quantity = models.PositiveIntegerField()
    location = models.CharField(
        max_length=255,
        default="Default Location",
        help_text="shelf number or wherever the product is physically located",
    )
