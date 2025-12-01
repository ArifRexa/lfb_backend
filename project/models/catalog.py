from django.db import models, transaction
from app.utils.mixins.models import NameModelMixin


class DeliveryMethod(NameModelMixin):
    requires_address = models.BooleanField(
        default=True,
        help_text="If true, delivery requires a physical address",
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order in which this delivery method appears in lists",
    )

    class Meta:
        ordering = ["order", "name"]


class WorkType(NameModelMixin):
    class Category(models.TextChoices):
        DESIGN = "design", "Design"
        MERCHANDISE = "merchandise", "Merchandise"
        DIGITAL = "digital", "Digital"

    category = models.CharField(max_length=32, choices=Category.choices)
    description = models.TextField(blank=True, default="")
    delivery_methods = models.ManyToManyField(
        DeliveryMethod, blank=True, related_name="+"
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order in which this work type appears in lists",
    )

    class Meta:
        ordering = ["name"]


class DecorationMethod(NameModelMixin):
    description = models.TextField(blank=True, default="")
    best_for = models.TextField(blank=True, default="")  # glossary text
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order in which this decoration method appears in lists",
    )

    class Meta:
        ordering = ["order", "name"]


class MerchItem(NameModelMixin):
    work_type = models.ForeignKey(
        WorkType, related_name="merch_items", on_delete=models.CASCADE
    )
    sizing_notes = models.TextField(blank=True, default="")
    decoration_methods = models.ManyToManyField(
        DecorationMethod, related_name="merch_items", blank=True
    )
    allow_brand_input = models.BooleanField(
        default=False,
        help_text="If true, users can suggest their own brand for this merch item",
    )
    allow_size_input = models.BooleanField(
        default=False,
        help_text="If true, users can input their own size for this merch item",
    )
    requires_single_item = models.BooleanField(
        default=False,
        help_text="If true, this merch item must be ordered individually (e.g., `for personalization`,'I am not sure`, etc.)",
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order in which this merch item appears in lists",
    )

    class Meta:
        ordering = ["order", "name"]


class MerchItemBrandSuggestion(NameModelMixin):
    merch_item = models.ForeignKey(
        MerchItem, related_name="brands", on_delete=models.CASCADE
    )
    url = models.URLField(blank=True, default="")

    class Meta:
        ordering = ["name"]
