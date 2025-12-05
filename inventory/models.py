from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.dateparse import parse_datetime
from app.utils.mixins.models import ModelMixin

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


class Product(ModelMixin):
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
